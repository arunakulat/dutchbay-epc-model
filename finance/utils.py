"""Consolidated utility functions for the finance module."""

from typing import Any, Dict, Iterable, Mapping, Optional


def get_nested(d: Dict[str, Any], path: Iterable[str], default: Any = None) -> Any:
    """Safely get nested dict value using dot-notation path."""
    result = d
    for key in path:
        if not isinstance(result, dict):
            return default
        result = result.get(key, default)
        if result is default:
            return default
    return result


def key_case_insensitive(mapping: Mapping[str, Any], key: str) -> Any:
    """Return the key of ``mapping`` that spells ``key`` in any capitals, or ``None``.

    Raises:
        ValueError: If the mapping holds ``key`` in two spellings. Only one of them could
            count, so choosing one would drop the other without a message.
    """
    key_lower = key.lower()
    matches = [name for name in mapping if str(name).lower() == key_lower]
    if len(matches) > 1:
        raise ValueError(
            f"{' and '.join(repr(str(name)) for name in matches)} are one setting written "
            "twice; keep one."
        )
    return matches[0] if matches else None


def lookup_case_insensitive(mapping: Mapping[str, Any], key: str) -> Any:
    """Return the value stored under ``key`` in any capitals, or ``None``.

    Refuses two spellings of the key, as :func:`key_case_insensitive` does.
    """
    name = key_case_insensitive(mapping, key)
    return None if name is None else mapping[name]


def as_float(v: Any, default: Optional[float] = None) -> Optional[float]:
    """Safely convert value to float with fallback."""
    if v is None:
        return default
    try:
        return float(v)
    except (ValueError, TypeError):
        return default


def as_int(v: Any, default: Optional[int] = None) -> Optional[int]:
    """Safely convert value to int with fallback."""
    if v is None:
        return default
    try:
        return int(v)
    except (ValueError, TypeError):
        return default
