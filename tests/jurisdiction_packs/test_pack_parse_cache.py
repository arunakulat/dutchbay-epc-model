"""Exact-content parsing reuse must not cache tax decisions or validated objects."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from analytics.jurisdiction_packs import schema


@pytest.fixture(autouse=True)
def clear_cache():
    schema._pack_json.cache_clear()
    yield
    schema._pack_json.cache_clear()


def test_repeated_loads_share_only_immutable_json(tmp_path: Path) -> None:
    source = schema.PACKS_ROOT / "lk" / "1.0.0.yaml"
    path = tmp_path / "pack.yaml"
    path.write_bytes(source.read_bytes())
    expected = schema.JurisdictionPack.model_validate_json(
        json.dumps(yaml.safe_load(source.read_text()), default=schema._json_default)
    )
    a = schema.load_pack_file(path)
    b = schema.load_pack_file(path)
    assert a == b == expected
    assert a is not b and a.parameters[0] is not b.parameters[0]
    assert schema._pack_json.cache_info().misses == 1
    assert schema._pack_json.cache_info().hits == 1


def test_same_path_same_size_same_mtime_edit_is_not_stale(tmp_path: Path) -> None:
    path = tmp_path / "pack.yaml"
    text = (schema.PACKS_ROOT / "lk" / "1.0.0.yaml").read_text()
    path.write_text(text)
    first = schema.load_pack_file(path)
    stamp = path.stat()
    edited = text.replace("version: 1.0.0", "version: 1.0.1", 1)
    assert edited != text and len(edited) == len(text)
    path.write_text(edited)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    second = schema.load_pack_file(path)
    assert first.version == "1.0.0" and second.version == "1.0.1"
    assert schema._pack_json.cache_info().misses == 2


def test_registered_identity_and_refusals_remain_live(tmp_path: Path) -> None:
    path = tmp_path / "lk" / "1.0.0.yaml"
    path.parent.mkdir()
    text = (schema.PACKS_ROOT / "lk" / "1.0.0.yaml").read_text()
    path.write_text(text)
    schema.load_registered_pack("LK", "1.0.0", root=tmp_path)
    path.write_text(text.replace("version: 1.0.0", "version: 1.0.1", 1))
    with pytest.raises(ValueError, match="declares LK 1.0.1"):
        schema.load_registered_pack("LK", "1.0.0", root=tmp_path)
    path.write_text(text + "\nunknown_field: true\n")
    for _ in range(2):
        with pytest.raises(ValidationError, match="unknown_field"):
            schema.load_registered_pack("LK", "1.0.0", root=tmp_path)
    path.write_text("[")
    for _ in range(2):
        with pytest.raises(yaml.YAMLError):
            schema.load_pack_file(path)
    path.write_text(text)
    assert schema.load_registered_pack("LK", "1.0.0", root=tmp_path).version == "1.0.0"
    path.unlink()
    with pytest.raises(FileNotFoundError):
        schema.load_registered_pack("LK", "1.0.0", root=tmp_path)


def test_cache_bounded_and_distinct_paths_isolated(tmp_path: Path) -> None:
    for i in range(40):
        assert schema._pack_json(f"x: {i}") == json.dumps({"x": i})
    assert schema._pack_json.cache_info().currsize == 32
    a, b = tmp_path / "a.yaml", tmp_path / "b.yaml"
    for path in (a, b):
        path.write_text("- invalid")
        with pytest.raises(ValueError, match=str(path)):
            schema.load_pack_file(path)
