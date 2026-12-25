"""No live output calls a lifted hold active (#2541, owner directive of 2026-12-21).

``analytics.run_identity.HOLD_UNION`` is the one list of active holds. A notice, an error
message or a configuration text that types the holds out goes stale when the owner lifts
one, as happened with F-5. These checks read every string the code can print, and every
configuration and template text. Docstrings and comments are not output and are not read.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from analytics.run_identity import HOLD_UNION

ROOT = Path(__file__).resolve().parents[2]
LIVE = ("analytics", "api", "app", "conf", "config", "finance", "scripts", "*.py")
#: Holds the owner has lifted. A text may name one only to say that it was lifted.
LIFTED = ("F-5",)
LIFTED_WORDING = re.compile(r"F-5\W+lifted\b|F-5\\s\+lifted", re.IGNORECASE)
#: Files that name F-5 for another reason than its status, each with that reason.
NAMES_IT_FOR_A_REASON = {
    "analytics/finance/f5_exit_evidence.py": "the evidence pack for lifting the hold",
    "conf/f5_exit_evidence_1893.yaml": "the settings of that evidence pack",
    "conf/wind_bess_options.yaml": (
        "its digest is part of a committed analysis that needs weather files from outside "
        "the repository; reword it when that analysis is next run"
    ),
    "config/module_roles.yaml": "describes the module that writes that evidence pack",
    "scripts/report_writer_bound_dbpl.py": "a pattern that finds hold names in a text",
    "scripts/transcript_extract.py": "a pattern that finds hold names in a text",
}
#: "HOLD (a, b)" and "HOLD_UNION (a, b)": a typed-out list of holds.
HOLD_LIST = re.compile(r"\bHOLDs?(?:_UNION| union)?\s*\(([^()]*)\)")
HOLD_TOKEN = re.compile(r"F-\d+|#\d{4}|v\d+\.\d+\.\d+")


def _tracked(*patterns: str) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", *patterns],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [
        name
        for name in out.split("\0")
        if name and not name.startswith(("tests/", "docs/"))
    ]


def _docstrings(tree: ast.AST) -> set[int]:
    """The ids of the string nodes that stand alone as a statement."""
    return {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }


def _python_texts(source: str) -> list[str]:
    """Every string in ``source`` except docstrings; an f-string's fixed parts are joined."""
    tree = ast.parse(source)
    skip = _docstrings(tree)
    texts: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            parts = [
                (
                    str(part.value)
                    if isinstance(part, ast.Constant)
                    else "{" + ast.unparse(part.value) + "}"
                )
                for part in node.values
                if isinstance(part, (ast.Constant, ast.FormattedValue))
            ]
            skip.update(id(part) for part in node.values)
            texts.append("".join(parts))
    texts.extend(
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in skip
    )
    return texts


def _yaml_texts(value: object) -> list[str]:
    if isinstance(value, dict):
        return [t for k, v in value.items() for t in (*_yaml_texts(k), *_yaml_texts(v))]
    if isinstance(value, list):
        return [t for item in value for t in _yaml_texts(item)]
    return [value] if isinstance(value, str) else []


def _texts(name: str, source: str) -> list[str]:
    if name.endswith(".py"):
        return _python_texts(source)
    if name.endswith((".yaml", ".yml")):
        return [t for doc in yaml.safe_load_all(source) for t in _yaml_texts(doc)]
    return [re.sub(r"\{#.*?#\}|<!--.*?-->", "", source, flags=re.DOTALL)]


def problems(name: str, texts: list[str]) -> list[str]:
    """The texts of ``name`` that call a lifted hold active or list an unknown hold."""
    found = []
    for text in texts:
        names_lifted = any(hold in text for hold in LIFTED)
        if (
            names_lifted
            and name not in NAMES_IT_FOR_A_REASON
            and not LIFTED_WORDING.search(text)
        ):
            found.append(f"{name}: names a lifted hold: {text.strip()[:160]!r}")
        for listed in HOLD_LIST.findall(text):
            tokens = HOLD_TOKEN.findall(listed)
            stale = [token for token in tokens if token not in HOLD_UNION]
            # One reference in brackets is the issue the text is about, not a list.
            if stale and len(tokens) > 1:
                found.append(f"{name}: lists {stale} as a hold: {text.strip()[:160]!r}")
    return found


def test_a_lifted_hold_is_not_in_the_active_list() -> None:
    assert not set(LIFTED) & set(HOLD_UNION)


def test_no_live_text_calls_a_lifted_hold_active() -> None:
    names = [
        name
        for name in _tracked(*LIVE)
        if name.endswith((".py", ".yaml", ".yml", ".j2", ".html"))
    ]
    assert len(names) > 100, "the scan found too few files to mean anything"
    found: list[str] = []
    for name in names:
        found += problems(name, _texts(name, (ROOT / name).read_text(encoding="utf-8")))
    assert (
        not found
    ), "take the active holds from analytics.run_identity.HOLD_UNION:\n" + "\n".join(
        found
    )


def test_each_exception_still_names_the_hold() -> None:
    for name in NAMES_IT_FOR_A_REASON:
        assert "F-5" in (ROOT / name).read_text(encoding="utf-8"), name


@pytest.mark.parametrize(
    "source",
    [
        'NOTICE = "Non-reliance: F-5, #1110, v15.6.1 active; screening only."',
        'GATES = ("HOLD-1110", "F-5", "TEST-02")',
        'raise ValueError(f"{x}: refused under active F-5")',
        'NOTICE = "HOLD (#1110, v15.6.1, #9999): screening only"',
    ],
)
def test_the_check_finds_a_stale_notice(source: str) -> None:
    assert problems("app/example.py", _python_texts(source))


@pytest.mark.parametrize(
    "source",
    [
        '"""Every figure here was once under the F-5 hold."""',
        "NOTICE = f\"HOLD ({', '.join(HOLD_UNION)}): screening only\"",
        'NOTICE = "HOLD (#1110, v15.6.1): F-5 lifted by Owner directive"',
    ],
)
def test_the_check_accepts_current_wording(source: str) -> None:
    assert problems("app/example.py", _python_texts(source)) == []
