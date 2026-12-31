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

import os
import re
from collections.abc import Iterator, Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml  # project core dependency

from app.api.scenario_access import may_use_committed_scenarios

#: Repository root (this file lives at ``<root>/api/path_safety.py``).
REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULTS_PATH = REPO_ROOT / "config" / "defaults.yaml"


class UnsafePathError(ValueError):
    """Raised when a caller-supplied path escapes the allowed roots."""


@lru_cache(maxsize=None)
def _listed(key: str) -> tuple[Any, ...]:
    """The entries of the list ``defaults.api.<key>``."""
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
    return tuple(names)


def _roots(key: str) -> tuple[Path, ...]:
    """Return the folders listed under ``defaults.api.<key>``, resolved."""
    return tuple((REPO_ROOT / str(name)).resolve() for name in _listed(key))


def _no_name(text: str) -> bool:
    """Whether the system would refuse this name anyway: too long, or not writable as one.

    Asked before a name is resolved, because that takes time with the square of its length.
    """
    try:
        return len(os.fsencode(text)) >= os.pathconf(REPO_ROOT, "PC_PATH_MAX")
    except UnicodeEncodeError:
        return True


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
    as given, and ``~`` has no special meaning. The path is fully resolved (``..`` segments and symlinks collapsed)
    *before* the containment check, so traversal cannot escape an allowed root.

    Raises
    ------
    UnsafePathError
        If ``candidate`` is empty, resolves outside every allowed root, or
        (when ``must_exist``) does not exist.
    """
    if not isinstance(candidate, str) or not candidate.strip():
        raise UnsafePathError("path must be a non-empty string.")
    if _no_name(candidate):
        raise UnsafePathError("path is too long or can't be the name of a file.")
    raw = Path(candidate)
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


def scenario_file(candidate: str) -> Path:
    """The committed scenario file at ``candidate``, for the account that owns those.

    To any other account no such file exists, and the answer is the one for a missing file.
    """
    confined_path(candidate)
    if not may_use_committed_scenarios():
        raise UnsafePathError(f"path {candidate!r} does not exist.")
    return confined_path(candidate, must_exist=True)


#: Settings that hold a file or folder, by the end of their name.
_FILE_SETTING = re.compile(
    r"(^|_)(path|paths|file|files|yaml|yml|json|csv|dir|directory|locator|manifest)$"
)
#: Settings that hold a file or a few words.
_FILE_OR_WORDS = re.compile(r"_(config|summary|settings|output|artifact)$")
_FILE_NAME = re.compile(
    r"\.(ya?ml|json|csv|tsv|txt|toml|ini|cfg|conf|env|pem|key|parquet|nc|xlsx?|db|sqlite3?"
    r"|log|py|sh|md|html?|xml|gz|zip)$",
    re.IGNORECASE,
)
_ABSOLUTE = re.compile(
    r"[/\\]|~(?!\d+$)[\w.-]*([/\\]|$)|[a-z]:[/\\]|file:", re.IGNORECASE
)
_SCHEME = re.compile(r"([a-z][a-z0-9+.-]+)://", re.IGNORECASE)
#: A made-up source, which no reader opens.
_MADE_UP = "synthetic"
#: Where the loader records a scenario's own file. Nothing opens it, and a scenario that was
#: read from a file and sent back carries it.
_SOURCE_RECORD = "meta.source_path"
_NO_FILE = frozenset({"", "-", "n/a", "none", "null", "tbd", "tbc", "pending"})


def _names_a_file(setting: str, text: str, label: bool = False) -> bool:
    """Whether a scenario value has to be checked as the name of a file.

    The answer depends on the text and the setting only, never on what is on the disk.
    Ordinary text such as ``kWh/m2`` and web addresses pass, except in a setting that
    holds a file: there every text is a file name. ``label`` says that nothing opens this
    setting in this run, so it counts as an ordinary one.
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
    words, ending = re.search(r"\s", text), _FILE_NAME.search(text)
    if not label:
        if _FILE_SETTING.search(setting):
            return True
        if _FILE_OR_WORDS.search(setting):
            return not words or len(parts) > 1 or bool(ending)
    return not scheme and not words and bool(ending)


def _texts(settings: object, where: str = "") -> Iterator[tuple[str, str]]:
    """Each text in ``settings``, after the dotted name of its setting."""
    if isinstance(settings, Mapping):
        for key, value in settings.items():
            yield from _texts(value, f"{where}.{key}" if where else str(key))
    elif isinstance(settings, (list, tuple)):
        for value in settings:
            yield from _texts(value, where)
    elif isinstance(settings, str):
        yield where, settings.strip()


def _file_names(
    settings: object, where: str = "", labels: frozenset[str] = frozenset()
) -> Iterator[tuple[str, str]]:
    """Each setting that names a file, by its dotted name, with the text."""
    for setting, text in _texts(settings, where):
        if setting != _SOURCE_RECORD and _names_a_file(
            setting.rsplit(".", 1)[-1].lower(), text, setting in labels
        ):
            yield setting, text


def _labels(run: Sequence[object]) -> frozenset[str]:
    """The settings that nothing opens in a run made of these scenarios and overrides.

    ``defaults.api.scenario_labels`` names each with the setting that decides it. All that
    the run states about the deciding setting must agree, however it is written.
    """
    stated: dict[str, set[str]] = {}
    for part in run:
        for setting, text in _texts(part):
            stated.setdefault(setting.lower(), set()).add(text)
    return frozenset(
        entry["setting"]
        for entry in _listed("scenario_labels")
        if stated.get(entry["when"]) == {entry["is"]}
    )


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
            config = yaml.safe_load(path.read_text("utf-8"))
        except yaml.YAMLError:
            continue
        for setting, text in _file_names(config):
            if setting in _listed("scenario_output_settings"):
                continue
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


def _inside(
    text: str, roots: Sequence[Path], names: frozenset[Path] = frozenset()
) -> bool:
    """Whether ``text`` leads into one of ``roots`` or to one of ``names``.

    The engine opens some files relative to the repository and some relative to the working
    folder, so both real places must be allowed. A link is followed first: the project has
    a few inside its settings folder. No web route can change a file or link in the allowed
    folders, so a name can't lead elsewhere between this check and the reading.
    """
    name = Path(text)
    if name.is_absolute() or "\\" in text or _SCHEME.match(text) or _no_name(text):
        return False
    for base in {REPO_ROOT, Path.cwd()}:
        try:
            place = (base / name).resolve()
        except (OSError, RuntimeError, ValueError):
            return False
        if place not in names and not any(place.is_relative_to(r) for r in roots):
            return False
    return True


def confine_scenario_files(settings: object, *run: object) -> None:
    """Refuse submitted settings that name a file outside the scenario folders.

    The web route that takes a whole scenario calls this before anything opens a file that
    the scenario names; a run from the command line does not. The other web routes and the
    jobs build their scenario from a committed one and typed fields that hold no file name.
    ``settings`` may be a scenario or a set of dotted overrides. The refusal is the same
    whether or not the file exists, and it names the setting but no folder of the server.

    A setting under ``defaults.api.scenario_output_settings`` says where a run from the
    command line writes. Nothing opens it here, so it may name any place in the output
    folders, whether or not a committed scenario has that name. Those folders stay closed
    to every other setting.

    Args:
        settings: What to check.
        run: The scenario and the overrides that run together, if ``settings`` is only a
            part of them.

    Raises:
        UnsafePathError: The message names the setting.
    """
    outputs = _listed("scenario_output_settings")
    for setting, text in _file_names(settings, labels=_labels(run or (settings,))):
        if setting in outputs:
            allowed = _inside(text, _roots("scenario_output_roots"))
        else:
            allowed = _inside(text, scenario_file_roots(), scenario_file_names())
        if not allowed:
            name = setting[:200].encode("utf-8", "replace").decode("utf-8")
            raise UnsafePathError(
                f"{name}: this text reads as the name of a file. A scenario may "
                "only name files in the project's scenario folders, as a path from the "
                "project folder."
            )
