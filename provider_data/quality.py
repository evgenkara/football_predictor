from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any


MIN_USABLE_STAT_PAIRS = 5
MIN_STARTERS_PER_TEAM = 11


def _present_number(value: Any) -> bool:
    """Return True for real numeric values, including zero."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def paired_stat_names(stats: Mapping[str, Any] | None) -> tuple[str, ...]:
    stats = stats or {}
    names = []
    for key, home_value in stats.items():
        if not key.startswith("home_"):
            continue
        name = key[5:]
        if _present_number(home_value) and _present_number(stats.get(f"away_{name}")):
            names.append(name)
    return tuple(sorted(set(names)))


CORE_STAT_GROUPS = {
    "shots": ("shots", "total_shots"),
    "shots_on_target": ("shots_on_goal", "shots_on_target"),
    "possession": ("possession", "ball_possession"),
    "corners": ("corners", "corner_kicks"),
    "fouls": ("fouls",),
}


def statistics_quality(stats: Mapping[str, Any] | None, *, conflicts=None) -> dict:
    pairs = paired_stat_names(stats)
    conflict_names = {
        str(key).removeprefix("home_").removeprefix("away_")
        for key in (conflicts or {})
    }

    usable_pairs = tuple(
        name for name in pairs if name not in conflict_names
    )
    usable_set = set(usable_pairs)

    missing_core = [
        group
        for group, aliases in CORE_STAT_GROUPS.items()
        if not usable_set.intersection(aliases)
    ]

    return {
        "available_pair_count": len(pairs),
        "usable_pair_count": len(usable_pairs),
        "is_usable": len(usable_pairs) >= MIN_USABLE_STAT_PAIRS,
        "is_complete": not missing_core and not conflicts,
        "missing_core_groups": missing_core,
        "paired_fields": list(pairs),
    }


def _player_identity(row: Mapping[str, Any]) -> tuple[str, str] | None:
    external_id = str(row.get("external_player_id") or "").strip()
    if external_id:
        return "id", external_id
    name = " ".join(str(row.get("player_name") or "").casefold().split())
    if name:
        return "name", name
    return None


def lineup_quality(players: Iterable[Mapping[str, Any]] | None) -> dict:
    unique = {"home": set(), "away": set()}
    for row in players or ():
        if not isinstance(row, Mapping) or not row.get("starter"):
            continue
        side = str(row.get("side") or "")
        identity = _player_identity(row)
        if side in unique and identity is not None:
            unique[side].add(identity)
    home = len(unique["home"])
    away = len(unique["away"])
    return {
        "home_starter_count": home,
        "away_starter_count": away,
        "is_complete": home >= MIN_STARTERS_PER_TEAM and away >= MIN_STARTERS_PER_TEAM,
    }


def event_has_content(event: Mapping[str, Any] | None) -> bool:
    if not isinstance(event, Mapping):
        return False
    event_type = str(event.get("event_type") or event.get("type") or "").strip().lower()
    return bool(event_type and event_type != "unknown")


def events_are_usable(events: Iterable[Mapping[str, Any]] | None) -> bool:
    return any(event_has_content(row) for row in (events or ()))
