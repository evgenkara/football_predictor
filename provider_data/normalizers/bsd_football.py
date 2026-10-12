"""BSD v2 pure parsers: typed canonical pairs plus lossless RAW provenance.

The complete provider response is *never* replaced or truncated; it remains
in immutable ProviderRawSnapshot.payload. This module only creates safe
materialized fields and an index of every other available response key.
"""
from __future__ import annotations

from math import isfinite

STATS_VERSION = "bsd_stats_v1"
LINEUPS_VERSION = "bsd_lineups_v1"
# Canonical names correspond to ProviderMatchStatisticsObservation.stats.
FIELD_MAP = {
    "ball_possession": "possession",
    "total_shots": "shots",
    "shots_on_target": "shots_on_goal",
    "shots_off_target": "shots_off_goal",
    "blocked_shots": "blocked_shots",
    "shots_inside_box": "shots_inside_box",
    "shots_outside_box": "shots_outside_box",
    "corner_kicks": "corners",
    "offsides": "offsides",
    "fouls": "fouls",
    "yellow_cards": "yellow_cards",
    "red_cards": "red_cards",
    "goalkeeper_saves": "goalkeeper_saves",
    "total_passes": "passes",
    "accurate_passes": "passes_accurate",
}
PERCENTAGES = {"ball_possession"}
CORE = {"ball_possession", "total_shots", "shots_on_target", "corner_kicks",
        "fouls", "yellow_cards", "red_cards", "offsides"}


def number(value, *, percentage=False):
    if type(value) not in (int, float) or not isfinite(value):
        return None
    if value < 0 or value > (100 if percentage else 100000):
        return None
    if not percentage and int(value) != value:
        return None
    return float(value) if percentage else int(value)


def index_payload(payload):
    """Discover nested keys for every object, without duplicating bulky values."""
    paths = set()
    def walk(value, path="", depth=0):
        if depth > 12:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                name = str(key)
                child_path = f"{path}.{name}" if path else name
                paths.add(child_path)
                walk(child, child_path, depth + 1)
        elif isinstance(value, list):
            if value:
                walk(value[0], f"{path}[]", depth + 1)
    walk(payload)
    return sorted(paths)


def normalize_stats(payload):
    bag = payload.get("stats") if isinstance(payload, dict) else None
    if not isinstance(bag, dict):
        bag = {}
    home = bag.get("home")
    away = bag.get("away")
    home = home if isinstance(home, dict) else {}
    away = away if isinstance(away, dict) else {}
    stats, source, conflicts = {}, {}, {}
    for raw_key, canonical in FIELD_MAP.items():
        h, a = (home.get(raw_key), away.get(raw_key))
        nh, na = (number(h, percentage=raw_key in PERCENTAGES),
                  number(a, percentage=raw_key in PERCENTAGES))
        if nh is None or na is None:
            continue
        stats["home_" + canonical] = nh
        stats["away_" + canonical] = na
        source[canonical] = {"raw_path": "stats.{side}." + raw_key,
                             "unit": "percent" if raw_key in PERCENTAGES else "count"}
    # BSD's measured and model-estimated xG must NEVER become one variable.
    xg_provenance = {}
    for side, data in (("home", home), ("away", away)):
        value = data.get("xg")
        if not isinstance(value, dict):
            continue
        estimate = value.get("estimated")
        actual = number(value.get("actual"), percentage=True)
        if actual is None or actual > 50:
            continue
        xg_provenance[side] = {"value": actual, "estimated": estimate,
                               "path": f"stats.{side}.xg.actual"}
        if estimate is False:
            stats[f"{side}_xg"] = actual
            source[f"{side}_xg"] = {"raw_path": f"stats.{side}.xg.actual",
                                   "measured": True}
    extra = {
        "raw_field_paths": index_payload(payload),
        "raw_snapshot_reference": True,
        "unmapped_home_keys": sorted(set(home) - set(FIELD_MAP) - {"xg"}),
        "unmapped_away_keys": sorted(set(away) - set(FIELD_MAP) - {"xg"}),
        "xg_provenance": xg_provenance,
        "shotmap_rows": len(payload.get("shotmap") or []) if isinstance(payload, dict)
                         and isinstance(payload.get("shotmap"), list) else 0,
        "momentum_rows": len(payload.get("momentum") or []) if isinstance(payload, dict)
                          and isinstance(payload.get("momentum"), list) else 0,
        "xg_per_minute_rows": len(payload.get("xg_per_minute") or []) if isinstance(payload, dict)
                              and isinstance(payload.get("xg_per_minute"), list) else 0,
    }
    pairs = len([x for x in source if not x.endswith("_xg")])
    return {
        "stats": stats, "source_types": source, "conflicts": conflicts,
        "available_pair_count": pairs,
        "conflict_count": 0,
        "is_complete": CORE.issubset({key for key, name in FIELD_MAP.items()
                                     if name in source}),
        "metadata": extra,
    }


def normalize_lineups(payload):
    result = {
        "players": [], "home_formation": "", "away_formation": "",
        "home_starter_count": 0, "away_starter_count": 0,
        "home_squad_count": 0, "away_squad_count": 0,
        "is_complete": False,
        "metadata": {"raw_field_paths": index_payload(payload),
                     "lineup_status": None, "beta": None},
    }
    if not isinstance(payload, dict):
        return result
    result["metadata"]["lineup_status"] = payload.get("lineup_status")
    result["metadata"]["beta"] = payload.get("beta")
    # Predicted XI/bench must never masquerade as confirmed teamsheets.
    if payload.get("lineup_status") != "confirmed" or payload.get("beta") is True:
        return result
    lineups = payload.get("lineups")
    if not isinstance(lineups, dict):
        return result

    for side in ("home", "away"):
        block = lineups.get(side)
        if not isinstance(block, dict):
            continue
        result[f"{side}_formation"] = str(block.get("formation") or "")[:32]
        starts = block.get("players")
        bench = block.get("substitutes")
        starts = starts if isinstance(starts, list) else []
        bench = bench if isinstance(bench, list) else []
        result[f"{side}_starter_count"] = len(starts)
        result[f"{side}_squad_count"] = len(starts) + len(bench)
        for i, (player, is_starter) in enumerate(
            [(p, True) for p in starts] + [(p, False) for p in bench]
        ):
            if not isinstance(player, dict):
                continue
            pid = player.get("id", player.get("player_id"))
            name = player.get("name", player.get("player_name"))
            result["players"].append({
                "side": side, "row_index": i, "starter": is_starter,
                "external_player_id": str(pid)[:128] if pid is not None else "",
                "external_player_code": "",
                "player_name": str(name or "")[:255],
                "shirt_number": str(player.get("shirt_number") or
                                    player.get("number") or "")[:16],
                "lineup_position": str(player.get("position") or
                                       player.get("pos") or "")[:32],
                "position_group": "",
                "metadata": {"source_row": player},
            })
    result["is_complete"] = (
        result["home_starter_count"] == result["away_starter_count"] == 11
        and len([p for p in result["players"] if p["starter"]]) == 22
        and all(p["player_name"] for p in result["players"] if p["starter"])
    )
    return result
