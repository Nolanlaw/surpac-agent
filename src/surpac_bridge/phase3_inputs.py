"""Input checks shared by the offline engineering operations."""

from math import isfinite
from numbers import Integral, Real

from .spatial_contracts import content_fingerprint


def finite(value, label, *, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        raise ValueError(f"{label} is out of range")
    return float(value)


def positive(value, label):
    result = finite(value, label)
    if result <= 0:
        raise ValueError(f"{label} must be positive")
    return result


def integer(value, label, *, minimum=0, maximum=None):
    if isinstance(value, bool) or not isinstance(value, Integral) or value < minimum or (
        maximum is not None and value > maximum
    ):
        raise ValueError(f"{label} must be an integer in the specified range")
    return int(value)


def vector(value, label, *, size=3, check=finite):
    if isinstance(value, (str, bytes, dict)) or len(value) != size:
        raise ValueError(f"{label} must have {size} coordinates")
    return tuple(check(item, label) for item in value)


def identifier(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a nonempty string")
    return value


def index_rows(rows, key):
    indexed = {}
    for row in rows:
        item_id = identifier(row[key], key)
        if item_id in indexed:
            raise ValueError(f"Duplicate {key}: {item_id}")
        indexed[item_id] = row
    return indexed


def provenance(method, **inputs):
    return {"method": method, "input_sha256": content_fingerprint(inputs)}
