"""BV-002B-HIST2 deterministic, leakage-safe historical research protocol.

This module never fits a model and never reads prospective odds snapshots.  The
pure feature functions accept labels neither as inputs nor as feature values.
"""
from bisect import bisect_left
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
from pathlib import Path
from statistics import mean

from football.research.eras import POST_A5_AT
from football.research.readiness import CONSENSUS_VERSION, consensus


POLICY_VERSION = "bv002b-hist2-v1"
HISTORICAL_COHORT_TYPES = {
    "EARLY_COLLECTED": "HIST_MARKET_EARLY",
    "PRE_CLOSING": "HIST_MARKET_PRE_CLOSING",
    "CLOSING": "HIST_MARKET_CLOSING",
}
PROSPECTIVE_COHORT_TYPE = "PROSPECTIVE_MAGICSCORE"
TIMING_CLASSES = tuple(HISTORICAL_COHORT_TYPES)
OUTCOMES = ("HOME", "DRAW", "AWAY")
STAT_FIELDS = ("shots", "shots_on_target", "possession", "corners", "cards", "xg")
DB_STAT_FIELDS = (
    "home_xg", "away_xg", "home_shots", "away_shots",
    "home_shots_on_goal", "away_shots_on_goal", "home_possession",
    "away_possession", "home_corners", "away_corners",
    "home_yellow_cards", "away_yellow_cards", "home_red_cards", "away_red_cards",
)
EXCLUSION_CODES = (
    "EXCLUDE_HIST_IDENTITY_CONFLICT", "EXCLUDE_HIST_SOURCE_QUALITY_WARNING",
    "EXCLUDE_HIST_NO_COMPLETE_MARKET", "EXCLUDE_HIST_UNSAFE_FEATURE_TIME",
    "EXCLUDE_HIST_INSUFFICIENT_PRIOR_HISTORY",
    "EXCLUDE_HIST_UNSUPPORTED_FEATURE_COVERAGE", "EXCLUDE_HIST_BAD_OUTCOME",
    "EXCLUDE_HIST_DUPLICATE_TARGET", "EXCLUDE_HIST_PROSPECTIVE_BOUNDARY",
    "EXCLUDE_HIST_OUTSIDE_FROZEN_PERIOD",
)
SPLIT_BOUNDS = {
    "TRAIN": ("2011-01-01T00:00:00+00:00", "2021-07-01T00:00:00+00:00"),
    "VALIDATION": ("2021-07-01T00:00:00+00:00", "2023-07-01T00:00:00+00:00"),
    "HISTORICAL_TEST": ("2023-07-01T00:00:00+00:00", "2026-07-01T00:00:00+00:00"),
}
MAJOR_DIVISIONS = frozenset(("E0", "D1", "I1", "SP1", "F1"))

FEATURE_FAMILY_POLICY = {
    "prior_team_results": "SAFE_IF_LAGGED",
    "prior_goals_scored_conceded": "SAFE_IF_LAGGED",
    "prior_xg": "SAFE_ONLY_FOR_RECENT_PERIOD",
    "prior_shots": "SAFE_ONLY_FOR_RECENT_PERIOD",
    "prior_possession": "SAFE_ONLY_FOR_RECENT_PERIOD",
    "prior_cards": "SAFE_ONLY_FOR_RECENT_PERIOD",
    "prior_corners": "SAFE_ONLY_FOR_RECENT_PERIOD",
    "prior_home_away_form": "SAFE_IF_LAGGED",
    "head_to_head_history": "SAFE_IF_LAGGED",
    "historical_player_participation": "SAFE_IF_LAGGED",
    "standings": "UNSAFE_WITH_CURRENT_DATA",
    "target_match_statistics": "POST_EVENT_ONLY",
    "target_match_xg": "POST_EVENT_ONLY",
    "target_match_lineups": "UNKNOWN_AVAILABILITY",
    "target_match_injuries": "UNKNOWN_AVAILABILITY",
    "coach_team_metadata": "UNKNOWN_AVAILABILITY",
    "competition_strength": "UNKNOWN_AVAILABILITY",
    "bookmaker_market_probabilities": "SAFE_IF_LAGGED",
}


def dt(value):
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    if value is None or value.tzinfo is None:
        raise ValueError("timezone-aware timestamp required")
    return value.astimezone(timezone.utc)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def historical_cohort_type(timing):
    try:
        return HISTORICAL_COHORT_TYPES[timing]
    except KeyError as exc:
        raise ValueError("Unsupported historical timing class") from exc


def clean_1x2(row, timing):
    return [o for o in row["observations"] if o["market"] == "1X2"
            and o["temporal_class"] == timing and o["identity_kind"] == "BOOKMAKER"
            and o["clean"] and o["captured_at"] is None
            and o["source_capture_timestamp"] is None]


def historical_consensus(observations):
    markets = [{"market": "1X2", "bookmaker_id": o["identity"],
                "outcomes": OUTCOMES, "odds": dict(zip(OUTCOMES, o["decimal_odds"]))}
               for o in observations]
    return consensus(markets)


def trusted_history_record(row, statistics=None):
    """Return a verified completed identity row, or None; scores are history only."""
    fixture = row.get("match__raw_data__api_football__fixture") or {}
    raw_goals = row.get("match__raw_data__api_football__goals") or {}
    score = row.get("match__raw_data__api_football__score") or {}
    fulltime = score.get("fulltime") or {}
    extra = score.get("extratime") or {}
    penalty = score.get("penalty") or {}
    home, away = row.get("match__home_score"), row.get("match__away_score")
    if (row.get("match__status") != "finished" or fixture.get("status", {}).get("short") != "FT"
            or fixture.get("status", {}).get("elapsed") != 90
            or type(home) is not int or type(away) is not int or home < 0 or away < 0
            or raw_goals != {"home": home, "away": away}
            or fulltime != {"home": home, "away": away}
            or any(v is not None for v in (*extra.values(), *penalty.values()))):
        return None
    kickoff = dt(row["match__start_timestamp"])
    if fixture.get("date") and dt(fixture["date"]) != kickoff:
        return None
    return {
        "match_id": row["match_id"], "kickoff": kickoff,
        "season_id": row["match__season_id"], "tournament_id": row["match__tournament_id"],
        "home_team_id": row["match__home_team_id"], "away_team_id": row["match__away_team_id"],
        "home_goals": home, "away_goals": away, "statistics": statistics or {},
    }


def build_history(identity_rows, statistics_by_match=None):
    """Index only trustworthy completed rows; selection is strictly by kickoff."""
    statistics_by_match = statistics_by_match or {}
    by_team = defaultdict(list)
    records = {}
    for source in identity_rows:
        record = trusted_history_record(source, statistics_by_match.get(source["match_id"]))
        if not record:
            continue
        records[record["match_id"]] = record
        by_team[record["home_team_id"]].append(record)
        by_team[record["away_team_id"]].append(record)
    for rows in by_team.values():
        rows.sort(key=lambda r: (r["kickoff"], r["match_id"]))
    return records, dict(by_team)


def _perspective(record, team_id):
    home = record["home_team_id"] == team_id
    stats = record["statistics"]
    prefix, opponent = ("home", "away") if home else ("away", "home")
    gf, ga = record[f"{prefix}_goals"], record[f"{opponent}_goals"]
    cards_for = _sum_optional(stats.get(f"{prefix}_yellow_cards"), stats.get(f"{prefix}_red_cards"))
    cards_against = _sum_optional(stats.get(f"{opponent}_yellow_cards"), stats.get(f"{opponent}_red_cards"))
    return {
        "match_id": record["match_id"], "kickoff": record["kickoff"],
        "season_id": record["season_id"], "venue": "HOME" if home else "AWAY",
        "goals_for": gf, "goals_against": ga,
        "points": 3 if gf > ga else 1 if gf == ga else 0,
        "xg_for": stats.get(f"{prefix}_xg"), "xg_against": stats.get(f"{opponent}_xg"),
        "shots_for": stats.get(f"{prefix}_shots"), "shots_against": stats.get(f"{opponent}_shots"),
        "shots_on_target_for": stats.get(f"{prefix}_shots_on_goal"),
        "shots_on_target_against": stats.get(f"{opponent}_shots_on_goal"),
        "possession_for": stats.get(f"{prefix}_possession"),
        "possession_against": stats.get(f"{opponent}_possession"),
        "corners_for": stats.get(f"{prefix}_corners"), "corners_against": stats.get(f"{opponent}_corners"),
        "cards_for": cards_for, "cards_against": cards_against,
    }


def _sum_optional(*values):
    return sum(values) if values and all(v is not None for v in values) else None


def _average(rows, field):
    values = [r[field] for r in rows if r[field] is not None]
    return mean(values) if values else None


def _window(rows):
    result = {"matches": len(rows), "match_ids": [r["match_id"] for r in rows],
              "latest_kickoff": rows[-1]["kickoff"].isoformat() if rows else None}
    for field in ("points", "goals_for", "goals_against", "xg_for", "xg_against",
                  "shots_for", "shots_against", "shots_on_target_for",
                  "shots_on_target_against", "possession_for", "possession_against",
                  "corners_for", "corners_against", "cards_for", "cards_against"):
        result[field + "_avg"] = _average(rows, field)
        result[field + "_available"] = sum(r[field] is not None for r in rows)
    return result


def team_features(history, team_id, target_kickoff, season_id):
    rows = history.get(team_id, [])
    keys = [(r["kickoff"], r["match_id"]) for r in rows]
    stop = bisect_left(keys, (target_kickoff, -1))
    # Convert only rows actually consumed. Some provider team IDs have very long
    # global histories, so materializing every prior row for every target is an
    # avoidable quadratic design.
    raw_prior = rows[:stop]
    recent = [_perspective(r, team_id) for r in raw_prior[-10:]]
    season = [_perspective(r, team_id) for r in raw_prior if r["season_id"] == season_id]
    venue = {}
    for side in ("HOME", "AWAY"):
        selected = []
        for record in reversed(raw_prior):
            perspective = _perspective(record, team_id)
            if perspective["venue"] == side:
                selected.append(perspective)
                if len(selected) == 5:
                    break
        venue[side] = _window(list(reversed(selected)))
    return {
        "last_3": _window(recent[-3:]), "last_5": _window(recent[-5:]),
        "last_10": _window(recent), "season_to_date": _window(season),
        "last_5_same_venue": venue,
    }


def build_football_features(target, history):
    """No label, target statistics, lineup, injury, or market argument is accepted."""
    kickoff = target["kickoff"]
    home = team_features(history, target["home_team_id"], kickoff, target["season_id"])
    away = team_features(history, target["away_team_id"], kickoff, target["season_id"])
    feature_match_ids = set()
    for side in (home, away):
        for name in ("last_3", "last_5", "last_10", "season_to_date"):
            feature_match_ids.update(side[name]["match_ids"])
        for name in ("HOME", "AWAY"):
            feature_match_ids.update(side["last_5_same_venue"][name]["match_ids"])
    if target["match_id"] in feature_match_ids:
        raise AssertionError("target match exposed in football history")
    return {"home": home, "away": away, "feature_time_rule": "prior_match.kickoff < target.kickoff"}


def feature_availability(features):
    result = {}
    for field in STAT_FIELDS:
        key = {"shots_on_target": "shots_on_target_for", "cards": "cards_for"}.get(field, field + "_for")
        result[field] = {
            side: features[side]["last_5"][key + "_available"] for side in ("home", "away")
        }
    result["prior_results"] = {side: features[side]["last_5"]["matches"] for side in ("home", "away")}
    return result


def timing_split(row):
    return {timing: clean_1x2(row, timing) for timing in TIMING_CLASSES}


def assign_split(kickoff):
    kickoff = dt(kickoff)
    found = [name for name, (start, end) in SPLIT_BOUNDS.items() if dt(start) <= kickoff < dt(end)]
    if len(found) > 1:
        raise AssertionError("chronological split overlap")
    return found[0] if found else None


def validate_split_policy():
    ordered = [(name, dt(start), dt(end)) for name, (start, end) in SPLIT_BOUNDS.items()]
    if any(start >= end for _, start, end in ordered):
        raise ValueError("invalid chronological split")
    if any(left[2] > right[1] for left, right in zip(ordered, ordered[1:])):
        raise ValueError("overlapping chronological split")
    return True


def candidate_universes(features, division, kickoff):
    available = feature_availability(features)
    result = []
    if min(available["prior_results"].values()) >= 5:
        result.append("UNIVERSE_A")
        if division in MAJOR_DIVISIONS:
            result.append("UNIVERSE_B")
        core = ("shots", "shots_on_target", "possession", "corners", "cards")
        if dt(kickoff) >= dt("2018-07-01T00:00:00+00:00") and all(
                min(available[field].values()) >= 3 for field in core):
            result.append("UNIVERSE_C")
    return result


def historical_target_allowed(kickoff):
    return dt(kickoff) < POST_A5_AT


def gzip_json_lines(path, rows):
    with Path(path).open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0, compresslevel=6) as zipped:
            with io.TextIOWrapper(zipped, encoding="utf-8", newline="\n") as stream:
                for row in rows:
                    stream.write(json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n")


@contextmanager
def gzip_json_writer(path):
    """Incremental deterministic writer used to keep full builds memory-bounded."""
    with Path(path).open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0, compresslevel=6) as zipped:
            with io.TextIOWrapper(zipped, encoding="utf-8", newline="\n") as stream:
                yield lambda row: stream.write(json.dumps(
                    row, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n")


def jsonable(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    return value
