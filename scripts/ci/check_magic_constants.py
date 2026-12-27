"""ARCH-01 guard: no new hardcoded model parameters in production code.

GWTF ``ARCH-01`` (Config-first architecture): "All scenario parameters and pipeline
modes live in YAML/JSON config files, not hardcoded ... code review rejects new magic
constants that change financial behaviour." The owner restated it on 17 Dec 2026:
"There should not be any hardcoded variables anywhere."

This scanner walks the production packages with the AST and reports every numeric
literal that looks like a model parameter:

* ``rate``: a float strictly between 0 and 1 (a percentage, share or factor);
* ``ratio``: ``Fraction``/``F``/``Decimal``/``D`` of two integer literals over a power
  of ten (``F(3, 10)``), a number with decimals given to one of them (``Decimal("1.3")``),
  or a division of two literals that leaves decimals (``13 / 10``);
* ``year``: an integer from 2020 to 2070;
* ``amount``: an integer or float of absolute value 10,000 or more;
* ``default``: a non-zero number given as the fallback of a config lookup,
  ``cfg.get("key", 1.25)``, and the same number in ``setdefault``, ``pop``, ``getattr``
  or ``cfg.key or 1.25``. When the scenario omits the key, that number silently
  becomes a model input, so the owner's REAL-YAML-first directive (#2541/7810629302)
  counts it as hardcoding whatever its size. Zero defaults ("absent means off") are
  not counted;
* ``argument``: a non-zero number given as the default of a function argument,
  ``def f(seed=123)``. A caller that leaves it out runs on that number unseen;
* ``field``: the same for a class field: ``rate: float = 0.05``, ``rate = 0.05``,
  ``field(default=0.05)`` or ``Field(0.05)``. The members of an ``Enum`` are not fields;
* ``constant``: a non-zero number given to a name at the top of a module, whatever its
  size: ``DEFAULT_MIN_DSCR_COVENANT = 1.3``. One that the first four kinds already cover is
  listed there and not twice.

A default may also be a tuple or a list, which counts once when it holds a non-zero number.

Unit conversions and numerical tolerances are not parameters, so powers of ten, hour
and day counts, and floats below 1e-4 are skipped, as are literals passed to
presentation keywords (``alpha``, ``fontsize``, ``figsize`` ...) and the defaults of
arguments and fields with those names. A literal can also be declared technical on its own
line with ``# arch01: <reason>``. The reason is required: a bare marker excuses nothing.

Existing hits are frozen in ``config/arch01/baseline.json`` (per file, per literal,
with a count) so the guard fails only on NEW hardcoding while the inventory is burned
down. A PR that removes a literal rewrites the baseline (``--write``) so the allowance
shrinks; stale entries are reported, not failed, so independent PRs never block each
other.

The baseline alone can be raised by the PR that it should stop. ``--base <git ref>`` closes
that: it scans the source at that ref with this same scanner and refuses any file that has
more of a literal than it had there, whatever the baseline says. A literal moved unchanged
to another file is not new. Because both sides use this scanner, a wider scanner does not
count old literals as new ones. CI runs it on every pull request against its base.

    python scripts/ci/check_magic_constants.py            # check against the baseline
    python scripts/ci/check_magic_constants.py --base origin/main   # nothing new since main
    python scripts/ci/check_magic_constants.py --write    # rewrite the baseline
    python scripts/ci/check_magic_constants.py --inventory docs/governance/arch01_inventory.md
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import math
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional, Sequence

ROOT = Path(__file__).resolve().parents[2]
#: Production code: these folders, and the modules at the repository root.
PACKAGES = (
    "finance",
    "analytics",
    "app",
    "wind_resource",
    "solar_resource",
    "hydro_resource",
    "api",
    "scripts",
    "analysis_tools",
    "config",
)
BASELINE = ROOT / "config" / "arch01" / "baseline.json"
#: Numbers below this are numerical tolerances.
TOLERANCE = 1e-4  # arch01: AST scanner numerical tolerance threshold
#: Mapping methods that take a key and the value to use when the key is missing.
LOOKUPS = frozenset({"get", "setdefault", "pop"})
MARKER = re.compile(r"# arch01:\s*\S")
RATIO_NAMES = frozenset({"F", "Fraction", "Decimal", "D"})
POWERS_OF_TEN = frozenset(10**k for k in range(1, 13))
#: Calls whose arguments are rounding or numerical precision, not parameters.
PRECISION_CALLS = frozenset({"quantize", "quantile", "round", "isclose", "allclose"})
UNIT_COUNTS = frozenset({3600, 8760, 8766, 8784, 86400, 525600, 31536000, 31557600})
PRESENTATION_KEYWORDS = frozenset(
    {
        "abs_tol",
        "alpha",
        "atol",
        "bbox_to_anchor",
        "bottom",
        "dpi",
        "figsize",
        "font_size",
        "fontsize",
        "height",
        "hspace",
        "left",
        "linewidth",
        "lw",
        "markersize",
        "ms",
        "pad",
        "rel_tol",
        "right",
        "rotation",
        "rtol",
        "s",
        "size",
        "tol",
        "top",
        "width",
        "wspace",
        "zorder",
    }
)


@dataclass(frozen=True)
class Hit:
    path: str
    line: int
    kind: str
    literal: str
    source: str

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.literal}"


def _number(node: ast.AST) -> Optional[float | int]:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        value = node.value
        assert isinstance(value, (int, float))
        return value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _number(node.operand)
        if v is None:
            return None
        return -v if isinstance(node.op, ast.USub) else v
    return None


def _classify(value: float | int) -> Optional[str]:
    if isinstance(value, bool):
        return None
    magnitude = abs(value)
    if isinstance(value, float) and TOLERANCE <= magnitude < 1 and magnitude != 0.5:
        return "rate"
    if (
        isinstance(value, int)
        and 2020 <= value <= 2070  # arch01: AST scanner calendar-year window
    ):
        return "year"
    if magnitude >= 10_000 and magnitude not in POWERS_OF_TEN:
        if magnitude in UNIT_COUNTS:
            return None
        return "amount"
    return None


def _ratio(node: ast.Call) -> Optional[str]:
    name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
    if name not in RATIO_NAMES or not node.args or node.keywords:
        return None
    if len(node.args) == 2:
        a, b = (_number(x) for x in node.args)
        if (
            isinstance(a, int)
            and isinstance(b, int)
            and b in POWERS_OF_TEN
            and a not in (0, 1)
            and a != b
        ):
            return f"{a}/{b}"
        return None
    arg = node.args[0]
    if len(node.args) == 1 and isinstance(arg, ast.Constant) and type(arg.value) is str:
        try:
            v = float(arg.value)
        except ValueError:
            return None
        if _classify(v) is not None or (_has_decimals(v) and abs(v) != 0.5):
            return arg.value
        return None
    number = _number(arg)
    if len(node.args) == 1 and number is not None and abs(number) > 1:
        return repr(number) if _has_decimals(number) else None
    return None


def _has_decimals(value: float) -> bool:
    return math.isfinite(value) and value != int(value)


def _division(node: ast.BinOp) -> Optional[str]:
    """``13 / 10``: a parameter written as a division of two literals."""
    a, b = _number(node.left), _number(node.right)
    if not isinstance(node.op, ast.Div) or a in (None, 0, 1) or not b:
        return None
    assert a is not None
    return f"{a!r}/{b!r}" if _has_decimals(a / b) else None


def _default_value(node: ast.AST) -> Optional[str]:
    """A non-zero number, or a tuple or list that holds one, as text."""
    value = _number(node)
    if value is not None:
        return repr(value) if value else None
    if isinstance(node, (ast.Tuple, ast.List)):
        numbers = [_number(item) for item in node.elts]
        if any(numbers):
            return ast.unparse(node)
    return None


def _config_default(node: ast.Call) -> Optional[tuple[ast.AST, str]]:
    """``x.get("key", <non-zero number>)``: the default node and ``key=value``.

    ``setdefault``, ``pop`` and ``getattr(x, "key", <number>)`` are the same lookup.
    """
    if node.keywords:
        return None
    if isinstance(node.func, ast.Name) and node.func.id == "getattr":
        arguments = node.args[1:]
    elif isinstance(node.func, ast.Attribute) and node.func.attr in LOOKUPS:
        arguments = node.args
    else:
        return None
    if len(arguments) != 2:
        return None
    key, default = arguments
    if not (isinstance(key, ast.Constant) and type(key.value) is str):
        return None
    value = _default_value(default)
    return None if value is None else (default, f"{key.value}={value}")


def _or_default(node: ast.BoolOp) -> Optional[tuple[ast.AST, str]]:
    """``cfg.key or <non-zero number>``: the number and ``or=value``."""
    value = _default_value(node.values[-1]) if isinstance(node.op, ast.Or) else None
    return None if value is None else (node.values[-1], f"or={value}")


def _argument_defaults(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda,
) -> Iterator[tuple[ast.AST, str]]:
    """The non-zero numeric defaults of a function's arguments, as ``name=value``."""
    spec = node.args
    positional = [*spec.posonlyargs, *spec.args]
    pairs: list[tuple[ast.arg, Optional[ast.expr]]] = [
        *zip(
            positional[len(positional) - len(spec.defaults) :],
            spec.defaults,
            strict=True,
        ),
        *zip(spec.kwonlyargs, spec.kw_defaults, strict=True),
    ]
    for argument, default in pairs:
        value = None if default is None else _default_value(default)
        if default is not None and value and argument.arg not in PRESENTATION_KEYWORDS:
            yield default, f"{argument.arg}={value}"


def _assigned(statement: ast.stmt) -> Optional[tuple[str, ast.expr]]:
    """The name and value of ``name = value`` or ``name: type = value``."""
    target: ast.expr
    value: Optional[ast.expr]
    if isinstance(statement, ast.AnnAssign):
        target, value = statement.target, statement.value
    elif isinstance(statement, ast.Assign) and len(statement.targets) == 1:
        target, value = statement.targets[0], statement.value
    else:
        return None
    if not isinstance(target, ast.Name) or value is None:
        return None
    return None if target.id in PRESENTATION_KEYWORDS else (target.id, value)


def _name(node: ast.expr) -> str:
    """The last part of ``name`` or ``module.name``, or an empty string."""
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else ""


def _is_enum(node: ast.ClassDef) -> bool:
    return any(_name(base).endswith(("Enum", "Flag")) for base in node.bases)


def _field_defaults(node: ast.ClassDef) -> Iterator[tuple[ast.AST, str]]:
    """The non-zero numeric defaults of a class's fields, as ``name=value``."""
    for statement in [] if _is_enum(node) else node.body:
        assigned = _assigned(statement)
        if assigned is None:
            continue
        name, default = assigned
        if isinstance(default, ast.Call):
            named = [k.value for k in default.keywords if k.arg == "default"]
            candidates = named or default.args[:1]
            if not candidates or not (
                isinstance(statement, ast.AnnAssign)
                or _name(default.func).lower().endswith("field")
            ):
                continue
            default = candidates[0]
        value = _default_value(default)
        if value:
            yield default, f"{name}={value}"


def _module_constants(tree: ast.Module) -> Iterator[tuple[ast.AST, str]]:
    """Non-zero numbers given to a name at the top of a module, as ``name=value``."""
    statements: list[ast.stmt] = list(tree.body)
    while statements:
        statement = statements.pop(0)
        if isinstance(statement, (ast.If, ast.Try)):
            handlers = getattr(statement, "handlers", [])
            statements[:0] = [
                *statement.body,
                *(inner for handler in handlers for inner in handler.body),
                *statement.orelse,
                *getattr(statement, "finalbody", []),
            ]
        assigned = _assigned(statement)
        if assigned is None:
            continue
        name, node = assigned
        value = _number(node)
        # Another kind lists the number, or it is a unit count or a tolerance.
        if (
            not value
            or _classify(value) is not None
            or abs(value) < TOLERANCE
            or abs(value) in UNIT_COUNTS
            or (abs(value) >= 1000 and abs(value) in POWERS_OF_TEN)
        ):
            continue
        yield node, f"{name}={value!r}"


def _skipped_nodes(tree: ast.AST) -> set[int]:
    """ids of nodes that are presentation keyword values or docstrings."""
    skipped: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg in PRESENTATION_KEYWORDS:
            skipped.update(id(n) for n in ast.walk(node.value))
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in PRECISION_CALLS:
                for arg in node.args[1:] if name in ("round", "isclose") else node.args:
                    skipped.update(id(n) for n in ast.walk(arg))
        if isinstance(node, ast.Subscript):
            # Indexing and slicing positions are structure, not parameters.
            skipped.update(id(n) for n in ast.walk(node.slice))
    return skipped


def _is_mask(segment: str) -> bool:
    return segment.lstrip("-+").lower().startswith(("0x", "0o", "0b"))


def scan_file(path: Path, root: Path = ROOT) -> list[Hit]:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    tree = ast.parse(text, filename=str(path))
    skipped = _skipped_nodes(tree)
    rel = path.relative_to(root).as_posix()
    hits: list[Hit] = []
    claimed: set[int] = set()

    def add(node: ast.AST, kind: str, literal: str) -> None:
        line = getattr(node, "lineno", 0)
        src = lines[line - 1] if 0 < line <= len(lines) else ""
        if MARKER.search(src):
            return
        hits.append(Hit(rel, line, kind, literal, src.strip()[:160]))

    # Defaults first: one literal is reported once, under the name it is the default of.
    for node in ast.walk(tree):
        defaults: list[tuple[str, ast.AST, str]] = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            defaults = [("argument", *found) for found in _argument_defaults(node)]
        elif isinstance(node, ast.ClassDef):
            defaults = [("field", *found) for found in _field_defaults(node)]
        for found_as, default_node, literal in defaults:
            claimed.update(id(n) for n in ast.walk(default_node))
            add(default_node, found_as, literal)

    for constant, literal in _module_constants(tree):
        segment = ast.get_source_segment(text, constant) or ""
        if not _is_mask(segment):
            claimed.update(id(n) for n in ast.walk(constant))
            add(constant, "constant", literal)

    for node in ast.walk(tree):
        if id(node) in skipped or id(node) in claimed:
            continue
        if isinstance(node, ast.BoolOp):
            or_default = _or_default(node)
            if or_default is not None:
                claimed.update(id(n) for n in ast.walk(or_default[0]))
                add(or_default[0], "default", or_default[1])
            continue
        if isinstance(node, ast.BinOp):
            division = _division(node)
            if division is not None:
                claimed.update(id(n) for n in ast.walk(node))
                add(node, "ratio", division)
            continue
        if isinstance(node, ast.Call):
            config_default = _config_default(node)
            if config_default is not None:
                default_node, default_literal = config_default
                claimed.update(id(n) for n in ast.walk(default_node))
                add(default_node, "default", default_literal)
            ratio = _ratio(node)
            if ratio is not None:
                claimed.update(id(n) for n in ast.walk(node))
                add(node, "ratio", ratio)
            continue
        value = _number(node)
        if value is None:
            continue
        if isinstance(node, ast.UnaryOp):
            claimed.add(id(node.operand))
        kind = _classify(value)
        if kind is None:
            continue
        segment = ast.get_source_segment(text, node) or ""
        if _is_mask(segment):
            continue
        add(node, kind, repr(value))
    return hits


def _is_excluded_source_parts(parts: tuple[str, ...]) -> bool:
    return any(
        p == "tests" or p.startswith("test_") or p == "__pycache__" for p in parts
    )


def iter_sources(root: Path = ROOT) -> Iterator[Path]:
    if (root / ".git").exists():
        listed = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root,
            capture_output=True,
            check=False,
        )
        if listed.returncode == 0:
            candidates: set[Path] = set()
            for raw in listed.stdout.split(b"\0"):
                if not raw:
                    continue
                rel = os.fsdecode(raw)
                if not rel.endswith(".py"):
                    continue
                parts = Path(rel).parts
                if (
                    len(parts) == 1 or parts[0] in PACKAGES
                ) and not _is_excluded_source_parts(parts):
                    path = root / rel
                    if not path.is_symlink() and path.is_file():
                        candidates.add(path)
            yield from sorted(candidates)
            return

    for path in sorted(root.glob("*.py")):
        if not path.is_symlink() and path.is_file():
            yield path
    for package in PACKAGES:
        pkg_dir = root / package
        if not pkg_dir.is_dir() or pkg_dir.is_symlink():
            continue
        for path in sorted(pkg_dir.rglob("*.py")):
            if path.is_symlink() or not path.is_file():
                continue
            parts = path.relative_to(root).parts
            if _is_excluded_source_parts(parts):
                continue
            yield path


def scan(root: Path = ROOT) -> list[Hit]:
    hits: list[Hit] = []
    for path in iter_sources(root):
        hits.extend(scan_file(path, root))
    return hits


def tally(hits: Sequence[Hit]) -> dict[str, dict[str, int]]:
    out: dict[str, Counter[str]] = {}
    for h in hits:
        out.setdefault(h.path, Counter())[h.key] += 1
    return {p: dict(sorted(c.items())) for p, c in sorted(out.items())}


def compare(
    current: dict[str, dict[str, int]], baseline: dict[str, dict[str, int]]
) -> tuple[list[str], list[str]]:
    """Return (new hardcoding, stale baseline entries)."""
    new: list[str] = []
    stale: list[str] = []
    for path, keys in current.items():
        for key, n in keys.items():
            allowed = baseline.get(path, {}).get(key, 0)
            if n > allowed:
                new.append(f"{path}: {key} x{n - allowed}")
    for path, keys in baseline.items():
        for key, n in keys.items():
            have = current.get(path, {}).get(key, 0)
            if have < n:
                stale.append(f"{path}: {key} (baseline {n}, now {have})")
    return new, stale


def _source_lines(hits: Sequence[Hit]) -> dict[tuple[str, str], Counter[str]]:
    """For each file and literal, how often each source line holds it."""
    out: dict[tuple[str, str], Counter[str]] = {}
    for h in hits:
        out.setdefault((h.path, h.key), Counter())[h.source] += 1
    return out


def new_since(current: Sequence[Hit], base: Sequence[Hit]) -> list[str]:
    """The literals in ``current`` that ``base`` did not have, file by file.

    A literal that left one file and reached another on an identical source line has moved,
    and is not new.
    """
    had, now = _source_lines(base), _source_lines(current)
    moved: Counter[tuple[str, str]] = (
        Counter()
    )  # (literal, source line) that left a file
    for (path, key), before in had.items():
        after = now.get((path, key), Counter())
        surplus = before.total() - after.total()
        for source in (before - after).elements():
            if surplus > 0:
                moved[(key, source)] += 1
                surplus -= 1
    new: list[str] = []
    for (path, key), after in sorted(now.items()):
        before = had.get((path, key), Counter())
        excess = after.total() - before.total()
        for source in (after - before).elements():
            if excess > 0 and moved[(key, source)] > 0:
                moved[(key, source)] -= 1
                excess -= 1
        if excess > 0:
            new.append(f"{path}: {key} x{excess}")
    return new


def scan_ref(ref: str, root: Path = ROOT) -> list[Hit]:
    """Scan the source as it was at a git ref, with this scanner.

    Raises:
        ValueError: git cannot read the ref here, for example in a shallow clone.
    """
    found = subprocess.run(
        ["git", "archive", "--format=tar", ref], cwd=root, capture_output=True
    )
    if found.returncode != 0:
        raise ValueError(
            f"cannot read {ref!r}: {found.stderr.decode(errors='replace').strip()}"
        )
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=io.BytesIO(found.stdout)) as archive:
            members = [
                m for m in archive.getmembers() if m.isdir() or m.name.endswith(".py")
            ]
            archive.extractall(folder, members=members, filter="data")
        return scan(Path(folder))


def load_baseline(path: Path = BASELINE) -> dict[str, dict[str, int]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != "dutchbay.arch01.baseline.v1":
        raise ValueError("unexpected ARCH-01 baseline schema")
    entries: dict[str, dict[str, int]] = data["entries"]
    return entries


def write_baseline(hits: Sequence[Hit], path: Path = BASELINE) -> None:
    data = {
        "schema": "dutchbay.arch01.baseline.v1",
        "rule": "ARCH-01",
        "note": (
            "Hardcoded numeric literals in production code that predate the ARCH-01 "
            "guard (17 Dec 2026) or its wider scan (24 Dec 2026, #2697). Each must move "
            "to YAML config or be marked '# arch01: <reason>' as a technical constant. "
            "Counts may only fall."
        ),
        "total": len(hits),
        "entries": tally(hits),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, indent=1, sort_keys=False) + "\n", encoding="utf-8"
    )


def render_inventory(hits: Sequence[Hit]) -> str:
    by_file: dict[str, list[Hit]] = {}
    for h in hits:
        by_file.setdefault(h.path, []).append(h)
    kinds = Counter(h.kind for h in hits)
    out = [
        "# ARCH-01 hardcoded-value inventory",
        "",
        "Generated by `python scripts/ci/check_magic_constants.py --inventory`. Do not edit",
        "by hand. Each row is a numeric literal in production code that looks like a model",
        "parameter. Each must either move to YAML config or be marked",
        "`# arch01: <reason>` as a technical constant (a unit conversion, a numerical",
        "tolerance, a fixed calendar or a presentation choice).",
        "",
        f"Total: **{len(hits)}** in **{len(by_file)}** files "
        f"({', '.join(f'{k} {n}' for k, n in sorted(kinds.items()))}).",
        "",
        "| File | Hits |",
        "|---|---|",
    ]
    for path, rows in sorted(by_file.items(), key=lambda x: (-len(x[1]), x[0])):
        out.append(f"| `{path}` | {len(rows)} |")
    for path, rows in sorted(by_file.items()):
        out += [
            "",
            f"## `{path}`",
            "",
            "| Line | Kind | Literal | Source |",
            "|---|---|---|---|",
        ]
        for h in sorted(rows, key=lambda r: r.line):
            src = h.source.replace("|", "\\|").replace("`", "'")
            out.append(f"| {h.line} | {h.kind} | `{h.literal}` | {src} |")
    return "\n".join(out) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--write", action="store_true", help="rewrite the baseline")
    parser.add_argument("--inventory", type=Path, help="write the Markdown inventory")
    parser.add_argument("--base", help="git ref that this tree may not add to")
    args = parser.parse_args(argv)
    hits = scan()
    if args.base:
        try:
            base_hits = scan_ref(args.base)
        except ValueError as error:
            print(f"ARCH-01: {error}")
            return 1
        added = new_since(hits, base_hits)
        if added:
            print(
                f"ARCH-01: hardcoded values that {args.base} does not have. Raising the"
            )
            print("baseline does not allow them. Move each to YAML config, or mark a")
            print("technical constant with '# arch01: <reason>':")
            for line in added:
                print("  " + line)
            return 1
        print(
            f"ARCH-01: nothing new since {args.base} "
            f"({len(base_hits)} there, {len(hits)} here)"
        )
    if args.inventory:
        args.inventory.write_text(render_inventory(hits), encoding="utf-8")
    if args.write:
        write_baseline(hits)
        print(f"ARCH-01 baseline written: {len(hits)} literals")
        return 0
    new, stale = compare(tally(hits), load_baseline())
    if new:
        print("ARCH-01: new hardcoded values. Move each to YAML config, or mark a")
        print("technical constant with '# arch01: <reason>':")
        for line in new:
            print("  " + line)
    if stale:
        # Informational: a burned-down literal. Rewrite the baseline in the PR that
        # removes it so the allowance shrinks; not a failure, so unrelated PRs that
        # land in any order do not block each other.
        print("ARCH-01: baseline entries no longer present (run --write to shrink):")
        for line in stale:
            print("  " + line)
    if new:
        return 1
    print(f"ARCH-01: {len(hits)} baselined literals, no new hardcoding")
    return 0


if __name__ == "__main__":
    sys.exit(main())
