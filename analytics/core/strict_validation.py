"""Zero-dependency strict scalar, boolean, integer, and dataclass finiteness validators.

Eliminates IEEE-754 ``NaN`` / ``+/-Inf`` comparison bypasses and Python/NumPy
boolean-as-number coercion (``isinstance(True, int) is True``) across contracts,
schema validators, and parameter resolvers (#2956).
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Mapping
from decimal import Decimal
from fractions import Fraction
from numbers import Integral, Real
from typing import Any


def is_boolean_scalar(value: Any) -> bool:
    """Return ``True`` for Python ``bool`` and NumPy ``bool`` / ``bool_`` scalars."""
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def is_finite_real(value: Any) -> bool:
    """Return ``True`` iff ``value`` is a finite real scalar and NOT a boolean."""
    if is_boolean_scalar(value):
        return False
    if isinstance(value, Decimal):
        return value.is_finite()
    if not isinstance(value, (int, float, Fraction, Real)):
        return False
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(numeric)


def is_strict_int(value: Any) -> bool:
    """Return ``True`` iff ``value`` is an integer scalar and NOT a boolean or float."""
    if is_boolean_scalar(value):
        return False
    return isinstance(value, (int, Integral))


def require_finite_real(value: Any, name: str = "value") -> float:
    """Validate and return ``value`` as a finite ``float``, rejecting booleans and strings.

    Args:
        value: Candidate scalar value.
        name: Field or parameter label included in error messages.

    Returns:
        Finite Python ``float``.

    Raises:
        ValueError: If ``value`` is boolean, non-real, ``NaN``, or ``+/-Inf``.
    """
    if is_boolean_scalar(value):
        raise ValueError(
            f"{name} must be a finite real number (boolean rejected), got {value!r}"
        )
    if not is_finite_real(value):
        raise ValueError(f"{name} must be a finite real number, got {value!r}")
    return float(value)


def require_positive_finite_real(value: Any, name: str = "value") -> float:
    """Validate and return ``value`` as a finite strictly positive ``float`` (``> 0``)."""
    numeric = require_finite_real(value, name)
    if numeric <= 0.0:
        raise ValueError(
            f"{name} must be a strictly positive finite number, got {value!r}"
        )
    return numeric


def require_nonnegative_finite_real(value: Any, name: str = "value") -> float:
    """Validate and return ``value`` as a finite non-negative ``float`` (``>= 0``)."""
    numeric = require_finite_real(value, name)
    if numeric < 0.0:
        raise ValueError(f"{name} must be a non-negative finite number, got {value!r}")
    return numeric


def require_strict_bool(value: Any, name: str = "value") -> bool:
    """Validate and return ``value`` as a strict Python ``bool``."""
    if type(value) is not bool:
        raise ValueError(
            f"{name} must be an explicit Python bool (True or False), got {value!r}"
        )
    return value


def require_strict_int(
    value: Any,
    name: str = "value",
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """Validate and return ``value`` as a non-boolean integer within optional bounds."""
    if not is_strict_int(value):
        raise ValueError(
            f"{name} must be an integer (boolean/float rejected), got {value!r}"
        )
    ival = int(value)
    if minimum is not None and ival < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {ival}")
    if maximum is not None and ival > maximum:
        raise ValueError(f"{name} must be <= {maximum}, got {ival}")
    return ival


def _annotation_allows_bool(annotation: Any) -> bool:
    text = (
        annotation
        if isinstance(annotation, str)
        else getattr(annotation, "__name__", str(annotation))
    )
    return any(tok in text for tok in ("bool", "Any", "object"))


def _annotation_is_pure_bool(annotation: Any) -> bool:
    text = (
        annotation
        if isinstance(annotation, str)
        else getattr(annotation, "__name__", str(annotation))
    )
    if "bool" not in text:
        return False
    return not any(
        tok in text
        for tok in (
            "int",
            "float",
            "Decimal",
            "Fraction",
            "str",
            "dict",
            "Mapping",
            "tuple",
            "list",
            "Sequence",
            "Any",
            "object",
        )
    )


def _check_value_tree_finiteness(
    value: Any,
    label: str,
    *,
    allow_bool: bool,
) -> None:
    if value is None:
        return
    if is_boolean_scalar(value):
        if not allow_bool:
            raise ValueError(f"{label} rejects boolean scalar {value!r}")
        if type(value) is not bool:
            raise ValueError(f"{label} requires native Python bool, got {value!r}")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{label} must be finite, got {value!r}")
        return
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"{label} must be finite Decimal, got {value!r}")
        return
    if isinstance(value, Real) and not isinstance(value, (int, Fraction)):
        if not math.isfinite(float(value)):
            raise ValueError(f"{label} must be finite real, got {value!r}")
        return
    if isinstance(value, (tuple, list, set, frozenset)):
        for idx, item in enumerate(value):
            _check_value_tree_finiteness(item, f"{label}[{idx}]", allow_bool=allow_bool)
        return
    if isinstance(value, Mapping):
        for k, v in value.items():
            _check_value_tree_finiteness(v, f"{label}[{k!r}]", allow_bool=True)


def validate_dataclass_scalars(instance: Any) -> None:
    """Enforce scalar finiteness and strict bool/numeric separation on a dataclass instance."""
    if not dataclasses.is_dataclass(instance) or isinstance(instance, type):
        raise ValueError("validate_dataclass_scalars requires a dataclass instance")
    cls_name = type(instance).__name__
    for f in dataclasses.fields(instance):
        val = getattr(instance, f.name)
        label = f"{cls_name}.{f.name}"
        if val is None:
            continue
        if _annotation_is_pure_bool(f.type):
            if type(val) is not bool:
                raise ValueError(
                    f"{label} must be an explicit bool (True or False), got {val!r}"
                )
            continue
        _check_value_tree_finiteness(
            val,
            label,
            allow_bool=_annotation_allows_bool(f.type),
        )


__all__ = [
    "is_boolean_scalar",
    "is_finite_real",
    "is_strict_int",
    "require_finite_real",
    "require_nonnegative_finite_real",
    "require_positive_finite_real",
    "require_strict_bool",
    "require_strict_int",
    "validate_dataclass_scalars",
]
