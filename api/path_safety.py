"""Confine caller-supplied file paths to a vetted set of repo roots (CASPER).

The ``/run-pipeline`` and ``/run-tornado`` endpoints accept caller-supplied
scenario and AEP-summary paths. Without confinement a caller could read an
arbitrary file via ``../`` traversal, an absolute path, or a symlink that
resolves outside the project. :func:`confined_path` resolves a candidate and
asserts it lives under one of the allowed roots sourced from
``config/defaults.yaml`` (``defaults.api.allowed_path_roots``), failing loud
otherwise (CESSPIT: the policy lives in config, not a Python literal).
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from functools import lru_cache
from pathlib import Path

import yaml  # project core dependency

#: Repository root (this file lives at ``<root>/api/path_safety.py``).
REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULTS_PATH = REPO_ROOT / "config" / "defaults.yaml"


_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class UnsafePathError(ValueError):
    """Raised when a caller-supplied path escapes the allowed roots."""


def _roots(key: str) -> tuple[Path, ...]:
    """Return the folders listed under ``defaults.api.<key>``, resolved."""
    data = yaml.safe_load(_DEFAULTS_PATH.read_text())
    try:
        names = data["defaults"]["api"][key]
    except (KeyError, TypeError) as exc:  # pragma: no cover - config-integrity guard
        raise UnsafePathError(
            f"config/defaults.yaml missing defaults.api.{key} "
            "(required to confine API file-path inputs)."
        ) from exc
    if not isinstance(names, list) or not names:
        raise UnsafePathError(f"defaults.api.{key} must be a non-empty list.")
    return tuple((REPO_ROOT / str(name)).resolve() for name in names)


@lru_cache(maxsize=1)
def allowed_roots() -> tuple[Path, ...]:
    """Return the absolute allowed roots from ``config/defaults.yaml``.

    Reads ``defaults.api.allowed_path_roots`` (a list of repo-relative directory
    names) and resolves each against :data:`REPO_ROOT`. Fails loud if the key is
    missing or malformed — an absent policy must never silently widen access.
    """
    return _roots("allowed_path_roots")


@lru_cache(maxsize=1)
def scenario_file_roots() -> tuple[Path, ...]:
    """The folders in which a submitted scenario may name a file."""
    return _roots("scenario_file_roots")


def confined_path(candidate: str, *, must_exist: bool = False) -> Path:
    """Resolve ``candidate`` and assert it lives under an allowed root.

    Relative paths resolve against the repository root; absolute paths are taken
    as given. The path is fully resolved (``..`` segments and symlinks collapsed)
    *before* the containment check, so traversal cannot escape an allowed root.

    Raises
    ------
    UnsafePathError
        If ``candidate`` is empty, resolves outside every allowed root, or
        (when ``must_exist``) does not exist.
    """
    if not isinstance(candidate, str) or not candidate.strip():
        raise UnsafePathError("path must be a non-empty string.")
    raw = Path(candidate).expanduser()
    resolved = (raw if raw.is_absolute() else REPO_ROOT / raw).resolve()
    roots = allowed_roots()
    if not any(resolved == root or resolved.is_relative_to(root) for root in roots):
        allowed = ", ".join(str(r.relative_to(REPO_ROOT)) for r in roots)
        raise UnsafePathError(
            f"path {candidate!r} resolves outside the allowed roots ({allowed})."
        )
    if must_exist and not resolved.exists():
        raise UnsafePathError(f"path {candidate!r} does not exist.")
    return resolved


#: Settings that hold a file or folder, by the end of their name.
_FILE_SETTING = re.compile(
    r"(^|_)(path|paths|file|files|yaml|yml|json|csv|dir|directory|locator|manifest)$"
    r"|_(config|summary|settings|output|artifact)$"
)
_FILE_NAME = re.compile(
    r"\.(ya?ml|json|csv|tsv|txt|toml|ini|cfg|conf|env|pem|key|parquet|nc|xlsx?|db|sqlite3?"
    r"|log|py|sh|md|html?|xml|gz|zip)$",
    re.IGNORECASE,
)
_ABSOLUTE = re.compile(r"[/\\]|~[\w.-]*([/\\]|$)|[a-z]:[/\\]|file:", re.IGNORECASE)
_SCHEME = re.compile(r"([a-z][a-z0-9+.-]+)://", re.IGNORECASE)
#: A made-up source, which no reader opens.
_MADE_UP = "synthetic"
#: Where the loader records a scenario's own file. Nothing opens it, and a scenario that was
#: read from a file and sent back carries it.
_SOURCE_RECORD = "meta.source_path"
_NO_FILE = frozenset({"", "-", "n/a", "none", "null", "tbd"})


def _names_a_file(setting: str, text: str) -> bool:
    """Whether a scenario value has to be checked as the name of a file.

    The answer depends on the text and the setting only, never on what is on the disk.
    Ordinary text such as ``kWh/m2`` and web addresses pass, except in a setting that
    holds a file: there every text is a file name.
    """
    parts = re.split(r"[/\\]", text)
    if ".." in parts or _ABSOLUTE.match(text):
        return True
    if any(re.match(r"\.[A-Za-z_]", part) for part in parts):
        return True
    if text.lower() in _NO_FILE:
        return False
    scheme = _SCHEME.match(text)
    if scheme and scheme.group(1).lower() == _MADE_UP:
        return False
    if _FILE_SETTING.search(setting):
        return True
    return not scheme and not re.search(r"\s", text) and bool(_FILE_NAME.search(text))


def _file_names(settings: object, where: str = "") -> Iterator[tuple[str, str]]:
    """Each setting that names a file, by its dotted name, with the text."""
    if isinstance(settings, Mapping):
        for key, value in settings.items():
            yield from _file_names(value, f"{where}.{key}" if where else str(key))
    elif isinstance(settings, (list, tuple)):
        for value in settings:
            yield from _file_names(value, where)
    elif isinstance(settings, str) and where != _SOURCE_RECORD:
        text = settings.strip()
        if _names_a_file(where.rsplit(".", 1)[-1].lower(), text):
            yield where, text


@lru_cache(maxsize=1)
def scenario_file_names() -> frozenset[Path]:
    """The files and folders elsewhere that committed scenarios name, one by one.

    They are read from the scenarios themselves, so no project is named in the settings
    (#2698). A committed scenario that names a file so makes that one file readable over
    the web, except in the folders under ``scenario_file_never``. Only the project's own
    scenarios folder counts: a scenario that a user submits or saves adds no name.

    Raises:
        UnsafePathError: If a link in that folder leads out of it.
    """
    folder, names = REPO_ROOT / "scenarios", set()
    held = sorted((folder, *folder.rglob("*")))
    if not all(path.resolve().is_relative_to(folder) for path in held):
        raise UnsafePathError("The scenarios folder holds a link that leads out of it.")
    for path in held:
        if path.suffix not in (".yaml", ".yml") or not path.is_file():
            continue
        try:
            config = yaml.load(path.read_text("utf-8"), Loader=_Loader)
        except yaml.YAMLError:
            continue
        for _, text in _file_names(config):
            parts = Path(text).parts
            plain = not any(part.startswith((".", "~", "/")) for part in parts)
            if (
                len(parts) > 1
                and plain
                and not _SCHEME.match(text)
                and "\\" not in text
            ):
                names.add((REPO_ROOT / text).resolve())
    never = _roots("scenario_file_never")
    return frozenset(
        name
        for name in names
        if name.is_relative_to(REPO_ROOT)
        and not any(name.is_relative_to(root) for root in never)
    )


def _inside(text: str) -> bool:
    """Whether ``text`` leads to a place that scenarios may name.

    The engine opens some files relative to the repository and some relative to the working
    folder, so both real places must be allowed. A link is followed first: the project has
    a few inside its settings folder. No web route can change a file or link in the allowed
    folders, so a name can't lead elsewhere between this check and the reading.
    """
    name = Path(text)
    if name.is_absolute() or "\\" in text or _SCHEME.match(text):
        return False
    for base in {REPO_ROOT, Path.cwd()}:
        try:
            place = (base / name).resolve()
        except (OSError, RuntimeError, ValueError):
            return False
        if place not in scenario_file_names() and not any(
            place.is_relative_to(root) for root in scenario_file_roots()
        ):
            return False
    return True


def confine_scenario_files(settings: object, where: str = "") -> None:
    """Refuse submitted settings that name a file outside the scenario folders.

    The web route that takes a whole scenario calls this before anything opens a file that
    the scenario names; a run from the command line does not. The other web routes and the
    jobs build their scenario from a committed one and typed fields that hold no file name.
    ``settings`` may be a scenario or a set of dotted overrides. The refusal is the same
    whether or not the file exists, and it names the setting but no folder of the server.

    Raises:
        UnsafePathError: The message names the setting.
    """
    for setting, text in _file_names(settings, where):
        if not _inside(text):
            raise UnsafePathError(
                f"{setting[:200]}: a scenario may only name files in the project's "
                "scenario folders, as a path from the project folder."
            )
