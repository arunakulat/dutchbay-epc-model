"""Read-only scenario YAML presentation for intake and lifecycle tools."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

from analytics.run_intake_editable_fields import section_editable_rows_report

_TOP_LEVEL_KEY = re.compile(r"^([A-Za-z_][\w]*):\s*(?:#.*)?$")
_DEFAULT_LINES_PER_PAGE = 120

# Keys often irrelevant on intake; still shown when expanding "complete file".
_OPTIONAL_SKIP_KEYS = frozenset({"metadata", "changelog", "revision_history"})


def split_yaml_top_level_sections(text: str) -> List[Tuple[str, str]]:
    """Split scenario text into top-level YAML sections, preserving comments."""
    lines = text.splitlines(keepends=True)
    if not lines:
        return [("File", "")]
    sections: List[Tuple[str, str]] = []
    current_key = "File header"
    start = 0
    for index, line in enumerate(lines):
        match = _TOP_LEVEL_KEY.match(line.rstrip("\n"))
        if match and not line.startswith((" ", "\t")):
            if index > start:
                sections.append((current_key, "".join(lines[start:index])))
            current_key = match.group(1)
            start = index
    sections.append((current_key, "".join(lines[start:])))
    return sections


def paginate_text(
    text: str, *, lines_per_page: int = _DEFAULT_LINES_PER_PAGE
) -> List[str]:
    """Split multiline text into fixed-size pages."""
    raw = text.splitlines(keepends=True)
    if not raw:
        return [""]
    pages: List[str] = []
    for offset in range(0, len(raw), lines_per_page):
        pages.append("".join(raw[offset : offset + lines_per_page]))
    return pages


def scenario_yaml_full_sections(
    path: Path,
    *,
    config: Optional[Mapping[str, Any]] = None,
    member_label: str = "",
    lines_per_page: int = _DEFAULT_LINES_PER_PAGE,
    skip_keys: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """Full YAML by top-level key, paginated for the intake UI."""
    text = path.read_text(encoding="utf-8")
    cfg = config if isinstance(config, Mapping) else {}
    omitted = frozenset(skip_keys or ())
    out: List[Dict[str, Any]] = []
    for key, body in split_yaml_top_level_sections(text):
        if key in omitted or key in _OPTIONAL_SKIP_KEYS:
            continue
        pages = paginate_text(body, lines_per_page=lines_per_page)
        editable_rows, truncated = section_editable_rows_report(
            cfg,
            key,
            file_text=text,
            member_label=member_label or path.name,
        )
        out.append(
            {
                "key": key,
                "title": key.replace("_", " "),
                "line_count": body.count("\n")
                + (1 if body and not body.endswith("\n") else 0),
                "pages": pages,
                "editable_rows": editable_rows,
                "truncated": truncated,
            }
        )
    return out


def bundle_member_paths(
    config: Mapping[str, Any], *, scenario_dir: Path
) -> List[Tuple[str, Path]]:
    """Return ``(role_label, path)`` for each bundle member declared on a scenario."""
    block = config.get("run_intake")
    if not isinstance(block, Mapping):
        return []
    bundle = block.get("bundle")
    if not isinstance(bundle, Mapping):
        return []
    members = bundle.get("members")
    if not isinstance(members, list):
        return []
    rows: List[Tuple[str, Path]] = []
    base_dir = scenario_dir.resolve()
    for item in members:
        if not isinstance(item, Mapping):
            continue
        raw_name = str(item.get("file") or "").strip()
        if not raw_name:
            continue
        if Path(raw_name).name != raw_name or raw_name in (".", ".."):
            raise ValueError(
                f"bundle member must be a plain filename, got {raw_name!r}"
            )
        candidate = scenario_dir / raw_name
        if candidate.is_symlink() or not candidate.resolve().is_relative_to(base_dir):
            raise ValueError(
                f"bundle member {raw_name!r} escapes scenario directory or is a symlink"
            )
        role = str(item.get("role") or raw_name)
        rows.append((role, candidate))
    return rows


def merged_yaml_full_sections_for_bundle(
    config: Mapping[str, Any],
    scenario_dir: Path,
    *,
    lines_per_page: int = _DEFAULT_LINES_PER_PAGE,
) -> List[Dict[str, Any]]:
    """Concatenate full YAML sections for every member of a bundle scenario."""
    sections: List[Dict[str, Any]] = []
    for role, member_path in bundle_member_paths(config, scenario_dir=scenario_dir):
        if not member_path.is_file():
            sections.append(
                {
                    "key": f"missing:{member_path.name}",
                    "title": f"Missing member — {member_path.name}",
                    "member": member_path.name,
                    "role": role,
                    "line_count": 0,
                    "pages": [f"(file not found: {member_path})"],
                }
            )
            continue
        member_cfg = yaml.safe_load(member_path.read_text(encoding="utf-8"))
        if not isinstance(member_cfg, Mapping):
            member_cfg = {}
        for sec in scenario_yaml_full_sections(
            member_path,
            config=member_cfg,
            member_label=member_path.name,
            lines_per_page=lines_per_page,
        ):
            sections.append(
                {
                    **sec,
                    "title": f"{member_path.name} — {sec['key']}",
                    "member": member_path.name,
                    "role": role,
                }
            )
    return sections
