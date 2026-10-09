from __future__ import annotations

from provider_data.normalizers.base import NormalizationOutput, number


VERSION = "api_football_canonical_v1"

STAT_MAP = {
    "Expected Goals": ("xg", False),
    "Total Shots": ("shots", True),
    "Shots on Goal": ("shots_on_goal", True),
    "Shots off Goal": ("shots_off_goal", True),
    "Blocked Shots": ("blocked_shots", True),
    "Shots insidebox": ("shots_inside_box", True),
    "Shots outsidebox": ("shots_outside_box", True),
    "Ball Possession": ("possession", False),
    "Corner Kicks": ("corners", True),
    "Offsides": ("offsides", True),
    "Fouls": ("fouls", True),
    "Yellow Cards": ("yellow_cards", True),
    "Red Cards": ("red_cards", True),
    "Goalkeeper Saves": ("goalkeeper_saves", True),
    "Total passes": ("passes", True),
    "Passes accurate": ("passes_accurate", True),
    "Passes %": ("passes_pct", False),
}


def _response(payload):
    return (payload or {}).get("response") or []


def normalize_statistics(payload):
    rows = _response(payload)
    stats = {}
    for side, team_row in zip(("home", "away"), rows[:2]):
        for row in team_row.get("statistics") or []:
            mapped = STAT_MAP.get(str(row.get("type") or ""))
            if not mapped:
                continue
            key, integer = mapped
            value = number(row.get("value"), integer=integer)
            if value is not None:
                stats[f"{side}_{key}"] = value
    return NormalizationOutput(stats=stats)


def normalize_lineups(payload):
    result = {"players": []}
    for side, block in zip(("home", "away"), _response(payload)[:2]):
        starters = block.get("startXI") or []
        substitutes = block.get("substitutes") or []
        result[f"{side}_formation"] = str(block.get("formation") or "")
        result[f"{side}_starter_count"] = len(starters)
        result[f"{side}_squad_count"] = len(starters) + len(substitutes)
        team_id = str((block.get("team") or {}).get("id") or "")
        for index, (wrapper, starter) in enumerate(
            [(x, True) for x in starters] + [(x, False) for x in substitutes]
        ):
            row = wrapper.get("player") or wrapper
            result["players"].append({
                "side": side, "row_index": index, "starter": starter,
                "external_team_id": team_id,
                "external_player_id": str(row.get("id") or ""),
                "player_name": str(row.get("name") or ""),
                "shirt_number": str(row.get("number") or ""),
                "lineup_position": str(row.get("pos") or ""),
                "position_group": str(row.get("pos") or ""),
                "metadata": {"grid": row.get("grid")},
            })
    result["is_complete"] = result.get("home_starter_count") == result.get("away_starter_count") == 11
    return NormalizationOutput(lineup=result)


def normalize_events(payload):
    events = []
    for index, row in enumerate(_response(payload)):
        time = row.get("time") or {}
        team = row.get("team") or {}
        player = row.get("player") or {}
        assist = row.get("assist") or {}
        events.append({
            "event_index": index,
            "external_event_id": str(row.get("id") or ""),
            "minute": number(time.get("elapsed"), integer=True),
            "added_time": number(time.get("extra"), integer=True),
            "event_type": str(row.get("type") or "unknown").lower(),
            "event_subtype": str(row.get("detail") or ""),
            "external_team_id": str(team.get("id") or ""),
            "external_player_id": str(player.get("id") or ""),
            "player_name": str(player.get("name") or ""),
            "related_player_id": str(assist.get("id") or ""),
            "related_player_name": str(assist.get("name") or ""),
            "details": {"comments": row.get("comments")},
        })
    return NormalizationOutput(events=tuple(events))
