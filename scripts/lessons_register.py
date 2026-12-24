"""Check, search and extend the LESSON-01 lessons register.

``check`` validates every lesson file. ``search`` returns the active lessons for a task.
``collect`` reads the agent folders named in ``conf/lessons_register.yaml`` and lists
passages about lessons that nobody has dealt with yet. ``dispose`` records what was done
with one of them.

Agent folders are private and the repository is public. ``collect`` therefore returns a
pointer (agent, file, line, digest) and never the passage, and it refuses a state directory
inside the repository. Turning a passage into a public lesson is a writing task, not a copy.

The register check proves structure and that cited rules, files and lessons exist. It does
not prove that a lesson is true, complete or safe to publish; a reviewer decides that.
"""

from __future__ import annotations

import csv
import glob
import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, Self, get_args

import hydra
import yaml
from omegaconf import DictConfig, OmegaConf
from pydantic import (
    BaseModel,
    ConfigDict,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

ROOT = Path(__file__).resolve().parents[1]
RULESET = "go_with_the_flow_rules_v3_0_clean.csv"
LEDGER = "dispositions.jsonl"
PRIVATE_RECORD = "private-record"

Theme = Literal[
    "verification",
    "review-and-authority",
    "git-and-custody",
    "config-and-data",
    "ci-and-dependencies",
    "finance-and-energy",
    "operations-and-continuity",
]
Agent = Literal[
    "owner",
    "claude",
    "codex",
    "gemini",
    "agy",
    "cursor",
    "grok",
    "copilot",
    "ollama",
    "other",
]
Disposition = Literal["registered", "duplicate", "not-a-lesson", "private"]

Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)
]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")]

_ISSUE = re.compile(r"#[1-9]\d*")
_PRIVATE = {
    "email address": re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),
    "local path": re.compile(r"(?:/Users/|/Volumes/|/home/|~/|[A-Z]:\\)"),
    "credential": re.compile(
        r"\b(?:gh[pousr]_|github_pat_|sk-|AKIA|xox[abpr]-)[A-Za-z0-9_-]{8,}"
        r"|-----BEGIN [A-Z ]*PRIVATE KEY"
        r"|\b[Bb]earer\s+[A-Za-z0-9._-]{12,}|(?i:\bpassword\s*[:=]\s*\S)"
    ),
    "phone number": re.compile(r"\+\d[\d ()-]{8,}\d|\b0\d{2}[ -]?\d{3}[ -]?\d{4}\b"),
}
_LESSON_WORD = re.compile(
    r"\blessons?\b|\blearnt\b|\blearned\b|\blearnings?\b|\bpitfalls?\b|\bgotchas?\b"
    r"|\bmistakes?\b|\broot cause\b|\bcorrection\b|\btraps?\b|\bpost-?mortem\b|\bretrospective\b|\bdo differently\b",
    re.IGNORECASE,
)
_LESSON_NAME = re.compile(r"lesson|learnt|learned|learning|pitfall|post-?mortem", re.I)
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BLOCK_START = re.compile(r"^(?:[-*+]|\d+[.)])\s+|^\|")
_UNDERLINE = re.compile(r"^(?:=+|-+)\s*$")
_BOOKKEEPING = re.compile(r"^\s*(?:modified|originSessionId):")
_FENCE = re.compile(r"^\s*(?:```|~~~)")


class LessonsError(ValueError):
    """The register, the request or the collector state is not usable."""


class Check(BaseModel):
    """How the practice is checked."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["automated", "review"]
    path: Text | None = None

    @model_validator(mode="after")
    def _path_matches_kind(self) -> Self:
        if (self.kind == "automated") != (self.path is not None):
            raise ValueError(
                "an automated check names its path; a review check does not"
            )
        return self


class Lesson(BaseModel):
    """One lesson: what went wrong, what to do, and which rule already covers it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: Text
    theme: Theme
    status: Literal["active", "superseded"]
    superseded_by: Slug | None = None
    recorded: date
    applies_when: Text
    failure: Text
    practice: Text
    rules: tuple[Text, ...]
    coverage: Literal["covered", "partial", "gap"]
    check: Check
    sources: tuple[Agent, ...]
    evidence: tuple[Text, ...]

    @field_validator("rules", "sources", "evidence")
    @classmethod
    def _non_empty_and_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or len(set(value)) != len(value):
            raise ValueError("list must be non-empty and without duplicates")
        return value

    @model_validator(mode="after")
    def _supersession_is_explicit(self) -> Self:
        if (self.status == "superseded") != (self.superseded_by is not None):
            raise ValueError("superseded_by is set exactly when status is superseded")
        return self


class _UniqueKeyLoader(yaml.SafeLoader):
    """Safe loader that refuses a repeated key instead of keeping the last one."""


def _unique_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    keys = [loader.construct_object(key, deep=True) for key, _ in node.value]
    if len(set(keys)) != len(keys):
        raise LessonsError("duplicate key")
    return {
        key: loader.construct_object(value, deep=True)
        for key, (_, value) in zip(keys, node.value, strict=True)
    }


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping
)


def _rule_ids(root: Path) -> set[str]:
    with (root / RULESET).open(encoding="utf-8", newline="") as handle:
        return {
            row["rule_id"]
            for row in csv.DictReader(handle)
            if row["status"] == "active"
        }


def _repo_file(root: Path, value: str) -> bool:
    path = (root / value).resolve()
    return path.is_relative_to(root.resolve()) and path.is_file()


def _field(kind: str, location: tuple[int | str, ...]) -> str:
    """Name a field from the schema, but never repeat a name the file made up."""
    if kind == "extra_forbidden":
        return "unknown field"
    return ".".join(map(str, location)) or "lesson"


def load_register(
    register: Path, root: Path = ROOT
) -> tuple[dict[str, Lesson], list[str]]:
    """Load every lesson file.

    Args:
        register: Directory with one ``<lesson-id>.yaml`` file per lesson.
        root: Repository root used to resolve rule IDs and evidence paths.

    Returns:
        The valid lessons by ID, and every problem found.
    """
    lessons: dict[str, Lesson] = {}
    problems: list[str] = []
    rules = _rule_ids(root)
    files = sorted(register.iterdir()) if register.is_dir() else []
    if not files:
        problems.append("the register is missing or empty")
    for path in files:
        if path.suffix != ".yaml" or not re.fullmatch(
            r"[a-z0-9]+(?:-[a-z0-9]+)*", path.stem
        ):
            problems.append(f"{path.name}: expected <lesson-id>.yaml in kebab-case")
            continue
        try:
            text = path.read_text(encoding="utf-8")
            lesson = Lesson.model_validate(yaml.load(text, Loader=_UniqueKeyLoader))
        except ValidationError as exc:
            problems.extend(
                f"{path.name}: {_field(err['type'], err['loc'])}: {err['msg']}"
                for err in exc.errors()
            )
            continue
        except (ValueError, yaml.YAMLError, TypeError) as exc:
            problems.append(f"{path.name}: unreadable lesson: {type(exc).__name__}")
            continue
        lessons[path.stem] = lesson
        # Name the kind of private text, never the text: this output reaches public CI logs.
        problems.extend(
            f"{path.name}: contains a {kind}"
            for kind, pattern in _PRIVATE.items()
            if pattern.search(text)
        )
        problems.extend(
            f"{path.name}: rules entry {position} is not an active rule"
            for position, rule in enumerate(lesson.rules, 1)
            if rule not in rules
        )
        problems.extend(
            f"{path.name}: evidence is not an issue number, a repository file or "
            f"'{PRIVATE_RECORD}'"
            for item in lesson.evidence
            if item != PRIVATE_RECORD
            and not _ISSUE.fullmatch(item)
            and not _repo_file(root, item)
        )
        if lesson.check.path and not _repo_file(root, lesson.check.path):
            problems.append(f"{path.name}: check path does not exist")
    titles: dict[str, str] = {}
    for lesson_id, lesson in lessons.items():
        first = titles.setdefault(lesson.title.casefold(), lesson_id)
        if first != lesson_id:
            problems.append(f"{lesson_id}.yaml: same title as {first}.yaml")
        if lesson.superseded_by:
            target = lessons.get(lesson.superseded_by)
            if target is None or target.status != "active":
                problems.append(
                    f"{lesson_id}.yaml: superseded_by is not an active lesson"
                )
    return lessons, problems


def search(
    lessons: Mapping[str, Lesson], theme: str | None = None, query: str | None = None
) -> list[dict[str, Any]]:
    """Return active lessons in ``theme`` whose text contains every word of ``query``."""
    words = (query or "").casefold().split()
    found = []
    for lesson_id, lesson in lessons.items():
        body = " ".join(
            (
                lesson_id,
                lesson.title,
                lesson.applies_when,
                lesson.failure,
                lesson.practice,
                *lesson.rules,
            )
        ).casefold()
        if (
            lesson.status == "active"
            and (theme is None or lesson.theme == theme)
            and all(word in body for word in words)
        ):
            found.append(
                {
                    "id": lesson_id,
                    "title": lesson.title,
                    "applies_when": lesson.applies_when,
                    "practice": lesson.practice,
                    "rules": list(lesson.rules),
                }
            )
    return found


def blocks(text: str, name: str) -> list[tuple[int, str, bool]]:
    """Split Markdown into blocks and mark the ones about lessons.

    A block counts when the file name, a heading above it or its own text mentions a
    lesson, however short it is. A block is one list item, table row, paragraph or front
    matter entry, so editing one item does not bring the whole file back.

    Args:
        text: Markdown source.
        name: File name.

    Returns:
        ``(line number, normalised text, about a lesson)`` for each block with a word in it.
    """
    whole_file = bool(_LESSON_NAME.search(name))
    headings: list[tuple[int, bool]] = []
    found: list[tuple[int, str, bool]] = []
    current: list[str] = []
    start = 0
    fenced = False

    def flush() -> None:
        nonlocal current
        body = " ".join(" ".join(current).split())
        current = []
        under_lesson = any(match for _, match in headings)
        if re.search(r"\w", body):
            marked = whole_file or under_lesson or bool(_LESSON_WORD.search(body))
            found.append((start, body, marked))

    lines = text.splitlines()
    fences = [i for i, line in enumerate(lines, 1) if _FENCE.match(line)]
    # A fence that never closes must not swallow the rest of the file.
    unclosed = fences[-1] if len(fences) % 2 else 0
    skip_until = 0

    def head(level: int, title: str) -> None:
        nonlocal headings
        headings = [item for item in headings if item[0] < level]
        headings.append((level, bool(_LESSON_WORD.search(title))))

    if lines and lines[0].strip() == "---":
        closing = next(
            (i for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), 0
        )
        skip_until = closing + 1 if closing else 0
        for number, line in enumerate(lines[1:closing], 2):
            if _BOOKKEEPING.match(line):
                continue
            if not line.startswith((" ", "\t")):
                flush()
            if line.strip():
                if not current:
                    start = number
                current.append(line.strip())
        flush()
    for number, line in enumerate(lines[skip_until:], skip_until + 1):
        if _FENCE.match(line) and number != unclosed:
            fenced = not fenced
        heading = None if fenced else _HEADING.match(line)
        if heading:
            flush()
            head(len(heading.group(1)), heading.group(2))
            continue
        if not fenced and len(current) == 1 and _UNDERLINE.match(line):
            title = current.pop()
            head(1 if line.startswith("=") else 2, title)
            continue
        if not fenced and (not line.strip() or _BLOCK_START.match(line)):
            flush()
        if line.strip():
            if not current:
                start = number
            current.append(line.strip())
    flush()
    return found


def passages(text: str, name: str) -> list[tuple[int, str]]:
    """Return ``(line number, normalised text)`` for each block about a lesson."""
    return [(line, body) for line, body, marked in blocks(text, name) if marked]


def _outside_repository(state_dir: Path, root: Path) -> Path:
    """Resolve the state directory and refuse one inside any repository checkout."""
    resolved = state_dir.expanduser().resolve()
    if resolved.is_relative_to(root.resolve()) or any(
        (parent / ".git").exists() for parent in (resolved, *resolved.parents)
    ):
        raise LessonsError("state_dir must be outside the repository")
    return resolved


def _dealt_with(state_dir: Path) -> set[str]:
    ledger = state_dir / LEDGER
    if not ledger.exists():
        return set()
    try:
        return {
            str(json.loads(line)["key"])
            for line in ledger.read_text(encoding="utf-8").splitlines()
            if line.strip()
        }
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise LessonsError(
            "the disposition ledger is damaged; repair it first"
        ) from exc


def _scan(sources: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """Find every lesson passage. The same passage in several files is one entry."""
    found: dict[str, dict[str, Any]] = {}
    absent: list[str] = []
    unreadable: list[str] = []
    read: set[Path] = set()
    unmarked = 0
    for agent, patterns in sources.items():
        for pattern in patterns:
            matches = sorted(
                glob.glob(
                    str(Path(pattern).expanduser()), recursive=True, include_hidden=True
                )
            )
            if not matches:
                absent.append(f"{agent}: {pattern}")
            for match in matches:
                path = Path(match).resolve()
                if path in read or path.is_dir():
                    continue
                read.add(path)
                try:
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    unreadable.append(str(path))
                    continue
                for line, body, marked in blocks(text, path.name):
                    if not marked:
                        unmarked += 1
                        continue
                    key = hashlib.sha256(body.encode()).hexdigest()
                    entry = found.setdefault(key, {"key": key, "seen_in": []})
                    entry["seen_in"].append(
                        {"agent": agent, "path": str(path), "line": line}
                    )
    return {
        "found": found,
        "files_read": len(read) - len(unreadable),
        "unmarked_blocks": unmarked,
        "absent": absent,
        "unreadable": unreadable,
    }


def collect(
    sources: Mapping[str, Sequence[str]],
    state_dir: Path,
    *,
    limit: int,
    root: Path = ROOT,
) -> dict[str, Any]:
    """List lesson passages that have no disposition yet, as pointers.

    Args:
        sources: Glob patterns by agent.
        state_dir: Private directory that holds the disposition ledger.
        limit: Largest number of entries to return. The full count is always reported.
        root: Repository root that must not contain ``state_dir``.

    Returns:
        Counts, absent patterns, unreadable files and the pending entries.
    """
    if limit < 1:
        raise LessonsError("limit must be at least 1")
    done = _dealt_with(_outside_repository(state_dir, root))
    scan = _scan(sources)
    pending = [entry for key, entry in scan["found"].items() if key not in done]
    return {
        "files_read": scan["files_read"],
        "passages": len(scan["found"]),
        "unmarked_blocks": scan["unmarked_blocks"],
        "pending": len(pending),
        "returned": min(limit, len(pending)),
        "absent": scan["absent"],
        "unreadable": scan["unreadable"],
        "entries": pending[:limit],
    }


def dispose(
    state_dir: Path,
    *,
    key: str,
    disposition: str,
    lessons: Iterable[str],
    lesson: str | None = None,
    note: str | None = None,
    root: Path = ROOT,
) -> dict[str, Any]:
    """Record what was done with one passage.

    Args:
        state_dir: Private directory that holds the disposition ledger.
        key: Digest reported by :func:`collect`.
        disposition: ``registered``, ``duplicate``, ``not-a-lesson`` or ``private``.
        lessons: IDs in the register.
        lesson: The lesson that holds the passage; required when registered or duplicate.
        note: Why; required when not a lesson or private.
        root: Repository root that must not contain ``state_dir``.

    Returns:
        The ledger entry that was appended.
    """
    target = _outside_repository(state_dir, root)
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        raise LessonsError("key must be a digest reported by collect")
    if disposition in ("registered", "duplicate"):
        if lesson not in set(lessons):
            raise LessonsError("name a lesson that is in the register")
    elif disposition in ("not-a-lesson", "private"):
        if lesson is not None or not (note or "").strip():
            raise LessonsError("give a note and no lesson")
    else:
        raise LessonsError("unknown disposition")
    if key in _dealt_with(target):
        raise LessonsError("this passage already has a disposition")
    entry = {
        "key": key,
        "disposition": disposition,
        "lesson": lesson,
        "note": note,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (target / LEDGER).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")
    return entry


def run(cfg: Mapping[str, Any], root: Path = ROOT) -> dict[str, Any]:
    """Run the configured action and return its JSON result."""
    action = cfg["action"]
    if action not in ("check", "search", "collect", "dispose"):
        raise LessonsError("action must be check, search, collect or dispose")
    if action == "collect":
        if not cfg["state_dir"]:
            raise LessonsError("state_dir is required")
        limit = cfg["limit"]
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise LessonsError("limit must be a whole number")
        result = collect(
            cfg["sources"], Path(str(cfg["state_dir"])), limit=limit, root=root
        )
        return {"action": action, "ok": True, **result}
    lessons, problems = load_register(root / cfg["register"], root)
    if action == "check" or problems:
        return {
            "action": action,
            "ok": not problems,
            "lessons": len(lessons),
            "coverage": {
                state: sum(item.coverage == state for item in lessons.values())
                for state in ("covered", "partial", "gap")
            },
            "problems": problems,
        }
    if action == "search":
        theme = cfg["theme"]
        if theme is not None and theme not in get_args(Theme):
            raise LessonsError("unknown theme")
        query = None if cfg["query"] is None else str(cfg["query"])
        found = search(lessons, theme, query)
        return {"action": action, "ok": True, "found": len(found), "lessons": found}
    if not cfg["state_dir"]:
        raise LessonsError("state_dir is required")
    entry = dispose(
        Path(str(cfg["state_dir"])),
        key=str(cfg["key"]),
        disposition=str(cfg["disposition"]),
        lessons=lessons,
        lesson=None if cfg["lesson"] is None else str(cfg["lesson"]),
        note=None if cfg["note"] is None else str(cfg["note"]),
        root=root,
    )
    return {"action": action, "ok": True, "entry": entry}


@hydra.main(version_base="1.3", config_path="../conf", config_name="lessons_register")
def main(cfg: DictConfig) -> None:
    """Print one JSON object. Exit 1 for register problems and 2 for a refused request."""
    try:
        values = OmegaConf.to_container(cfg, resolve=True)
        assert isinstance(values, dict)
        result = run({str(key): value for key, value in values.items()})
    except (LessonsError, OSError) as exc:
        print(json.dumps({"ok": False, "refused": str(exc)}))
        raise SystemExit(2) from None
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
