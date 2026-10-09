from __future__ import annotations

from provider_data.normalizers.base import NormalizationOutput, first, number


VERSION = "bsd_canonical_v1"

STAT_MAP = {
    "xg": ("xg", "expected_goals"),
    "shots": ("total_shots",),
    "shots_on_goal": ("shots_on_target",),
    "shots_off_goal": ("shots_off_target",),
    "blocked_shots": ("blocked_shots",),
    "shots_inside_box": ("shots_inside_box",),
    "shots_outside_box": ("shots_outside_box",),
    "possession": ("ball_possession",),
    "corners": ("corner_kicks",),
    "offsides": ("offsides",),
    "fouls": ("fouls",),
    "yellow_cards": ("yellow_cards",),
    "red_cards": ("red_cards",),
    "goalkeeper_saves": ("goalkeeper_saves", "total_saves"),
    "passes": ("passes",),
    "passes_accurate": ("accurate_passes",),
    "passes_pct": ("pass_accuracy_pct",),
}


def normalize_statistics(payload):
    full = (payload or {}).get("stats") or {}
    home = full.get("home") or {}
    away = full.get("away") or {}
    stats = {}
    source_types = {}
    for canonical, source_keys in STAT_MAP.items():
        integer = canonical not in {"xg", "possession", "passes_pct"}
        hv = number(first(home, *source_keys), integer=integer)
        av = number(first(away, *source_keys), integer=integer)
        source_types[canonical] = {"source_keys": source_keys}
        if hv is not None and av is not None:
            stats[f"home_{canonical}"] = hv
            stats[f"away_{canonical}"] = av
    return NormalizationOutput(stats=stats, source_types=source_types)


def normalize_lineups(payload):
    blocks = (payload or {}).get("lineups") or {}
    result = {"players": []}
    for side in ("home", "away"):
        block = blocks.get(side) or {}
        starters = block.get("players") or []
        substitutes = block.get("substitutes") or []
        result[f"{side}_formation"] = str(block.get("formation") or "")
        result[f"{side}_starter_count"] = len(starters)
        result[f"{side}_squad_count"] = len(starters) + len(substitutes)
        for row_index, (row, starter) in enumerate(
            [(item, True) for item in starters] + [(item, False) for item in substitutes]
        ):
            if not isinstance(row, dict):
                continue
            result["players"].append({
                "side": side,
                "row_index": row_index,
                "starter": starter,
                "external_team_id": str(block.get("team_id") or ""),
                "external_player_id": str(row.get("id") or ""),
                "player_name": str(row.get("name") or row.get("short_name") or ""),
                "shirt_number": str(row.get("jersey_number") or ""),
                "lineup_position": str(row.get("position") or ""),
                "position_group": str(row.get("position") or ""),
                "metadata": {"captain": bool(row.get("captain"))},
            })
    result["is_complete"] = (
        result.get("home_starter_count") == 11
        and result.get("away_starter_count") == 11
    )
    return NormalizationOutput(lineup=result)


def normalize_events(payload):
    events = []
    rejected = []
    for index, row in enumerate((payload or {}).get("incidents") or []):
        if not isinstance(row, dict) or not row.get("type"):
            rejected.append({"index": index, "reason": "missing_type"})
            continue
        minute = number(row.get("minute"), integer=True)
        events.append({
            "event_index": index,
            "external_event_id": str(row.get("id") or ""),
            "minute": minute,
            "added_time": number(first(row, "added", "injury_time"), integer=True),
            "event_type": str(row.get("type") or "unknown").lower(),
            "event_subtype": str(first(row, "incident_type", "subtype", "text") or ""),
            "side": "home" if row.get("home") is True else ("away" if row.get("home") is False else str(row.get("side") or "")),
            "external_team_id": str(row.get("team_id") or ""),
            "external_player_id": str(first(row, "player_id", "playerId") or ""),
            "player_name": str(first(row, "player_name", "playerName") or ""),
            "related_player_id": str(first(row, "assist_id", "related_player_id") or ""),
            "related_player_name": str(first(row, "assist_name", "related_player_name") or ""),
            "home_score": number(row.get("home_score"), integer=True),
            "away_score": number(row.get("away_score"), integer=True),
            "details": row,
        })
    return NormalizationOutput(events=tuple(events), rejected=tuple(rejected))
