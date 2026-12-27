"""JSON-first query CLI for ``config/analysis_catalogue.yaml`` (#2882).

Usage::

    python scripts/list_analyses.py
    python scripts/list_analyses.py family=gis_terrain
    python scripts/list_analyses.py technology=wind
    python scripts/list_analyses.py family=resource_producer technology=wind
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml
from omegaconf import OmegaConf
from omegaconf.errors import OmegaConfBaseException

CATALOGUE_SCHEMA = "dutchbay.analysis_catalogue.v1"
VALID_FAMILIES = frozenset(
    {
        "gis_terrain",
        "resource_producer",
        "synthetic_grid_qsts",
        "intake_advisory_sensitivity",
        "standalone_cli_ui_ci",
        "runtime_qualification",
    }
)
_REQUIRED_ENTRY_KEYS = frozenset(
    {
        "id",
        "module",
        "entrypoint",
        "family",
        "applicable_technologies",
        "required_inputs",
        "optional_dependencies",
        "output_contract",
        "private_output_required",
    }
)
REPO_ROOT = Path(__file__).resolve().parents[1]
CATALOGUE_PATH = REPO_ROOT / "config" / "analysis_catalogue.yaml"


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"Duplicate YAML key in analysis catalogue: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def _require_non_empty_str_list(
    value: Any, *, field_name: str, allow_empty: bool
) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be a list of strings")
    if not allow_empty and not value:
        raise ValueError(f"{field_name} must be a non-empty list of strings")
    out: list[str] = []
    for item_idx, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{field_name}[{item_idx}] must be a non-empty string")
        out.append(item)
    return out


def _is_trusted_os_symlink_ancestor(ancestor: Path) -> bool:
    if sys.platform != "darwin":
        return False
    resolved = ancestor.resolve()
    if ancestor.parent == Path("/") and resolved == Path("/private") / ancestor.name:
        return True
    home = Path.home()
    if ancestor.parent in (home, home.resolve()) and resolved.is_relative_to(
        Path("/Volumes")
    ):
        return True
    return False


def _check_safe_catalogue_path(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing to read symlinked catalogue path: {path}")
    ancestor = path.parent
    while ancestor != ancestor.parent:
        if ancestor.is_symlink() and not _is_trusted_os_symlink_ancestor(ancestor):
            raise ValueError(
                f"Refusing to traverse symlinked directory component: {ancestor}"
            )
        ancestor = ancestor.parent
    if not path.is_file():
        raise ValueError(f"Catalogue path does not exist or is not a file: {path}")


def load_analysis_catalogue(path: Path = CATALOGUE_PATH) -> dict[str, Any]:
    """Load and strictly validate ``config/analysis_catalogue.yaml``."""
    target = Path(path)
    _check_safe_catalogue_path(target)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        raw_text = stream.read()
    raw = yaml.load(raw_text, Loader=_UniqueSafeLoader)  # nosec B506
    if not isinstance(raw, Mapping):
        raise ValueError("analysis_catalogue.yaml must be a mapping")
    if raw.get("schema") != CATALOGUE_SCHEMA:
        raise ValueError(
            f"Unsupported analysis catalogue schema: {raw.get('schema')!r}"
        )
    entries = raw.get("entries")
    if not isinstance(entries, list) or not entries:
        raise ValueError("analysis_catalogue.yaml must define a non-empty entries list")
    seen_ids: set[str] = set()
    seen_mods: set[str] = set()
    validated_entries: list[dict[str, Any]] = []
    for idx, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise ValueError(f"entries[{idx}] must be a mapping")
        keys = set(entry.keys())
        if keys != _REQUIRED_ENTRY_KEYS:
            missing = sorted(_REQUIRED_ENTRY_KEYS - keys)
            extra = sorted(str(k) for k in keys - _REQUIRED_ENTRY_KEYS)
            raise ValueError(
                f"entries[{idx}]: schema key mismatch (missing={missing}, extra={extra})"
            )
        for str_key in ("id", "module", "entrypoint", "family", "output_contract"):
            val = entry[str_key]
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"entries[{idx}].{str_key} must be a non-empty string")
        eid = entry["id"].strip()
        mod = entry["module"].strip()
        fam = entry["family"].strip()
        if eid in seen_ids:
            raise ValueError(f"entries[{idx}]: duplicate id {eid!r}")
        if mod in seen_mods:
            raise ValueError(f"entries[{idx}]: duplicate module {mod!r}")
        if fam not in VALID_FAMILIES:
            raise ValueError(f"entries[{idx}]: invalid family {fam!r}")
        _require_non_empty_str_list(
            entry["applicable_technologies"],
            field_name=f"entries[{idx}].applicable_technologies",
            allow_empty=False,
        )
        _require_non_empty_str_list(
            entry["required_inputs"],
            field_name=f"entries[{idx}].required_inputs",
            allow_empty=False,
        )
        _require_non_empty_str_list(
            entry["optional_dependencies"],
            field_name=f"entries[{idx}].optional_dependencies",
            allow_empty=True,
        )
        if not isinstance(entry["private_output_required"], bool):
            raise ValueError(
                f"entries[{idx}].private_output_required must be a boolean"
            )
        seen_ids.add(eid)
        seen_mods.add(mod)
        validated_entries.append(dict(entry))
    return {"schema": CATALOGUE_SCHEMA, "entries": validated_entries}


def filter_analyses(
    catalogue: Mapping[str, Any],
    *,
    family: Optional[str] = None,
    technology: Optional[str] = None,
) -> dict[str, Any]:
    """Filter validated catalogue entries by optional ``family`` and ``technology``."""
    if family is not None:
        if not isinstance(family, str) or not family.strip():
            raise ValueError(
                f"Invalid family filter {family!r}; expected one of {sorted(VALID_FAMILIES)}"
            )
        if family not in VALID_FAMILIES:
            raise ValueError(
                f"Invalid family filter {family!r}; expected one of {sorted(VALID_FAMILIES)}"
            )
    valid_techs = frozenset(
        str(t).strip().lower()
        for entry in catalogue["entries"]
        for t in entry.get("applicable_technologies", [])
        if isinstance(t, str) and t.strip()
    )
    tech_norm: Optional[str] = None
    if technology is not None:
        if not isinstance(technology, str) or not technology.strip():
            raise ValueError(
                f"Invalid technology filter {technology!r}; expected one of {sorted(valid_techs)}"
            )
        tech_norm = technology.strip().lower()
        if tech_norm not in valid_techs:
            raise ValueError(
                f"Invalid technology filter {technology!r}; expected one of {sorted(valid_techs)}"
            )
    matched = []
    for entry in catalogue["entries"]:
        if family is not None and entry["family"] != family:
            continue
        if tech_norm is not None:
            techs = [str(t).lower() for t in entry.get("applicable_technologies", [])]
            if tech_norm not in techs and "all" not in techs:
                continue
        matched.append(entry)
    return {
        "schema": CATALOGUE_SCHEMA,
        "count": len(matched),
        "filters": {"family": family, "technology": tech_norm},
        "entries": matched,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Parse OmegaConf key=value overrides and emit filtered catalogue JSON."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        overrides = OmegaConf.from_cli(args)
        raw_container = OmegaConf.to_container(overrides, resolve=False)
    except (OmegaConfBaseException, ValueError) as exc:
        print(
            json.dumps({"error": f"invalid CLI arguments: {type(exc).__name__}"}),
            file=sys.stderr,
        )
        return 2
    if not isinstance(raw_container, Mapping):
        print(
            json.dumps({"error": "CLI overrides must form a mapping"}),
            file=sys.stderr,
        )
        return 2
    allowed = {"family", "technology"}
    unknown = sorted(str(k) for k in raw_container.keys() if str(k) not in allowed)
    if unknown:
        print(
            json.dumps({"error": f"unknown override(s): {unknown}"}),
            file=sys.stderr,
        )
        return 2
    parsed: dict[str, str] = {}
    for key, val in raw_container.items():
        if not isinstance(val, str):
            print(
                json.dumps({"error": f"override {key!r} must be a string"}),
                file=sys.stderr,
            )
            return 2
        if "${" in val:
            print(
                json.dumps(
                    {
                        "error": f"interpolation syntax is not allowed in override {key!r}"
                    }
                ),
                file=sys.stderr,
            )
            return 2
        parsed[str(key)] = val
    try:
        catalogue = load_analysis_catalogue()
        result = filter_analyses(
            catalogue,
            family=parsed.get("family"),
            technology=parsed.get("technology"),
        )
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
