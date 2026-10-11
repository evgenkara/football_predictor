from __future__ import annotations

from collections import defaultdict


STATISTICS_NORMALIZATION_VERSION = "goal_stats_v3"
LINEUP_NORMALIZATION_VERSION = "goal_lineup_v1"

# Backward-compatible alias; remove after all callers migrate.
NORMALIZATION_VERSION = STATISTICS_NORMALIZATION_VERSION


STAT_MAP = {
    "Shots Total": (
        "home_shots",
        "away_shots",
        "int",
    ),
    "Shots On Goal": (
        "home_shots_on_goal",
        "away_shots_on_goal",
        "int",
    ),
    "Shots Off Goal": (
        "home_shots_off_goal",
        "away_shots_off_goal",
        "int",
    ),
    "Shots Blocked": (
        "home_blocked_shots",
        "away_blocked_shots",
        "int",
    ),
    "Shots Inside Box": (
        "home_shots_inside_box",
        "away_shots_inside_box",
        "int",
    ),
    "Shots Outside Box": (
        "home_shots_outside_box",
        "away_shots_outside_box",
        "int",
    ),
    "Ball Possession": (
        "home_possession",
        "away_possession",
        "pct",
    ),
    "Corners": (
        "home_corners",
        "away_corners",
        "int",
    ),
    "Offsides": (
        "home_offsides",
        "away_offsides",
        "int",
    ),
    "Fouls": (
        "home_fouls",
        "away_fouls",
        "int",
    ),
    "Yellow Cards": (
        "home_yellow_cards",
        "away_yellow_cards",
        "int",
    ),
    "Red Cards": (
        "home_red_cards",
        "away_red_cards",
        "int",
    ),
    "Saves": (
        "home_goalkeeper_saves",
        "away_goalkeeper_saves",
        "int",
    ),
    "Passes Total": (
        "home_passes",
        "away_passes",
        "int",
    ),
    "Passes Accurate": (
        "home_passes_accurate",
        "away_passes_accurate",
        "int",
    ),
}


CORE_TYPES = {
    "Shots Total",
    "Shots On Goal",
    "Shots Off Goal",
    "Shots Blocked",
    "Shots Inside Box",
    "Shots Outside Box",
    "Ball Possession",
    "Corners",
    "Fouls",
    "Yellow Cards",
    "Saves",
    "Passes Total",
    "Passes Accurate",
}


def _number(value, kind):
    if value is None:
        return None

    s = str(value).strip()

    if not s:
        return None

    if kind == "pct":
        s = s.rstrip("%").strip()

    try:
        x = float(s)
    except (TypeError, ValueError):
        return None

    if kind == "int":
        if not x.is_integer():
            return None
        return int(x)

    return x


def normalize_statistics_payload(payload):
    data = (payload or {}).get("data") or {}
    match = data.get("match") or {}

    rows = match.get("fullTime") or []

    by_type = defaultdict(list)

    for row in rows:
        if not isinstance(row, dict):
            continue

        stat_type = str(
            row.get("type") or ""
        ).strip()

        if stat_type in STAT_MAP:
            by_type[stat_type].append(row)

    stats = {}
    conflicts = {}
    source_types = {}

    resolved_types = set()

    for stat_type, (
        home_key,
        away_key,
        kind,
    ) in STAT_MAP.items():

        candidates = by_type.get(
            stat_type,
            [],
        )

        source_types[stat_type] = {
            "count": len(candidates),
        }

        parsed = []

        for row in candidates:
            home = _number(
                row.get("home"),
                kind,
            )
            away = _number(
                row.get("away"),
                kind,
            )

            if home is None or away is None:
                continue

            parsed.append(
                (home, away)
            )

        unique = []

        for pair in parsed:
            if pair not in unique:
                unique.append(pair)

        source_types[stat_type][
            "unique_value_count"
        ] = len(unique)

        if len(unique) == 1:
            home, away = unique[0]

            stats[home_key] = home
            stats[away_key] = away

            resolved_types.add(
                stat_type
            )

        elif len(unique) > 1:
            # GOAL schema forensic v2:
            #
            # For Ball Possession, 10/10 cross-provider conflict
            # cases showed the LAST valid fullTime row was closer
            # to API-Football than the first row; 5/10 were exact.
            #
            # This rule is deliberately field-specific.
            # Do NOT generalize it to Corners or other duplicates.
            if stat_type == "Ball Possession":
                home, away = unique[-1]

                stats[home_key] = home
                stats[away_key] = away

                resolved_types.add(
                    stat_type
                )

                source_types[stat_type][
                    "duplicate_resolution"
                ] = "last_valid_row"

                source_types[stat_type][
                    "duplicate_candidates"
                ] = [
                    {
                        "home": h,
                        "away": a,
                    }
                    for h, a in unique
                ]

            elif stat_type == "Corners":
                # GOAL schema forensic v3:
                #
                # Full-time corners are cumulative and therefore cannot
                # be smaller than the already observed first-half count.
                #
                # Resolve ONLY when:
                #   1. firstHalf contains exactly one unique valid pair;
                #   2. exactly one conflicting fullTime candidate is
                #      monotonic relative to that firstHalf pair.
                #
                # Otherwise preserve the conflict as NULL.
                first_half_rows = (
                    match.get("firstHalf")
                    or []
                )

                first_half_pairs = []

                for row in first_half_rows:
                    if not isinstance(row, dict):
                        continue

                    if (
                        str(
                            row.get("type")
                            or ""
                        ).strip()
                        != "Corners"
                    ):
                        continue

                    fh_home = _number(
                        row.get("home"),
                        "int",
                    )
                    fh_away = _number(
                        row.get("away"),
                        "int",
                    )

                    if (
                        fh_home is None
                        or fh_away is None
                    ):
                        continue

                    pair = (
                        fh_home,
                        fh_away,
                    )

                    if (
                        pair
                        not in first_half_pairs
                    ):
                        first_half_pairs.append(
                            pair
                        )

                valid = []

                if len(first_half_pairs) == 1:
                    fh_home, fh_away = (
                        first_half_pairs[0]
                    )

                    valid = [
                        pair
                        for pair in unique
                        if (
                            pair[0] >= fh_home
                            and pair[1] >= fh_away
                        )
                    ]

                if (
                    len(first_half_pairs) == 1
                    and len(valid) == 1
                ):
                    home, away = valid[0]

                    stats[home_key] = home
                    stats[away_key] = away

                    resolved_types.add(
                        stat_type
                    )

                    source_types[stat_type][
                        "duplicate_resolution"
                    ] = (
                        "first_half_monotonic_unique"
                    )

                    source_types[stat_type][
                        "first_half_reference"
                    ] = {
                        "home": (
                            first_half_pairs[0][0]
                        ),
                        "away": (
                            first_half_pairs[0][1]
                        ),
                    }

                    source_types[stat_type][
                        "duplicate_candidates"
                    ] = [
                        {
                            "home": h,
                            "away": a,
                        }
                        for h, a in unique
                    ]

                    source_types[stat_type][
                        "monotonic_valid_candidates"
                    ] = [
                        {
                            "home": h,
                            "away": a,
                        }
                        for h, a in valid
                    ]

                else:
                    conflicts[stat_type] = [
                        {
                            "home": home,
                            "away": away,
                        }
                        for home, away in unique
                    ]

                    source_types[stat_type][
                        "first_half_candidates"
                    ] = [
                        {
                            "home": h,
                            "away": a,
                        }
                        for h, a in first_half_pairs
                    ]

                    source_types[stat_type][
                        "monotonic_valid_candidates"
                    ] = [
                        {
                            "home": h,
                            "away": a,
                        }
                        for h, a in valid
                    ]

            else:
                conflicts[stat_type] = [
                    {
                        "home": home,
                        "away": away,
                    }
                    for home, away in unique
                ]

    return {
        "stats": stats,
        "conflicts": conflicts,
        "source_types": source_types,
        "available_pair_count": len(
            resolved_types
        ),
        "conflict_count": len(
            conflicts
        ),
        "is_complete": CORE_TYPES.issubset(
            resolved_types
        ),
        "resolved_types": sorted(
            resolved_types
        ),
        "missing_core_types": sorted(
            CORE_TYPES - resolved_types
        ),
    }


def normalize_lineup_payload(payload):
    data = (payload or {}).get("data") or {}

    result = {
        "home_formation": str(
            data.get("homeFormation") or ""
        ),
        "away_formation": str(
            data.get("awayFormation") or ""
        ),
        "players": [],
    }

    counts = {}

    for side in ("home", "away"):
        block = data.get(side) or {}

        starters = (
            block.get("startingLineups")
            or []
        )

        substitutes = (
            block.get("substitutes")
            or []
        )

        counts[f"{side}_starter_count"] = (
            len(starters)
        )

        counts[f"{side}_squad_count"] = (
            len(starters)
            + len(substitutes)
        )

        rows = (
            [(x, True) for x in starters]
            + [(x, False) for x in substitutes]
        )

        for row_index, (
            row,
            starter,
        ) in enumerate(rows):

            if not isinstance(row, dict):
                continue

            result["players"].append({
                "side": side,
                "row_index": row_index,
                "starter": starter,
                "external_player_id": str(
                    row.get("playerId")
                    or ""
                ),
                "external_player_code": str(
                    row.get("playerKey")
                    or ""
                ),
                "player_name": str(
                    row.get("lineupPlayer")
                    or ""
                ),
                "shirt_number": str(
                    row.get("lineupNumber")
                    or ""
                ),
                "lineup_position": str(
                    row.get("lineupPosition")
                    or ""
                ),
                "position_group": str(
                    row.get("playerPosition")
                    or ""
                ),
                "metadata": {
                    "player_country": (
                        row.get("playerCountry")
                    ),
                    "player_age": (
                        row.get("playerAge")
                    ),
                },
            })

    result.update(counts)

    result["is_complete"] = bool(
        counts.get(
            "home_starter_count"
        ) == 11
        and counts.get(
            "away_starter_count"
        ) == 11
        and result["home_formation"]
        and result["away_formation"]
    )

    return result
