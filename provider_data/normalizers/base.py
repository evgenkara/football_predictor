from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class NormalizationOutput:
    stats: dict[str, Any] = field(default_factory=dict)
    conflicts: dict[str, Any] = field(default_factory=dict)
    source_types: dict[str, Any] = field(default_factory=dict)
    lineup: dict[str, Any] = field(default_factory=dict)
    events: tuple[dict[str, Any], ...] = ()
    rejected: tuple[dict[str, Any], ...] = ()


def number(value, *, integer=False):
    if isinstance(value, dict):
        value = value.get("actual", value.get("value"))
    if isinstance(value, str):
        value = value.strip().rstrip("%")
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if integer:
        return int(result) if result.is_integer() else None
    return result


def first(mapping, *keys):
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None
