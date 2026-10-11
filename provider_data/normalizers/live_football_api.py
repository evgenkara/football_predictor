"""Live Football API match-statistics normalizer for provider_data (P26).

Pure payload normalization; *never* merges LFA and API-Football measurements.
Requires independently verified identity in the replay layer. No HTTP/ORM calls.
A new version is mandatory whenever mapping semantics change.
"""
from __future__ import annotations

import math
import re
from datetime import datetime

from provider_data.normalizers.base import NormalizationOutput

VERSION = "live_football_api_stats_shadow_v1"

# Use existing provider_data canonical stat keys, not football.MatchStatistics names.
# The original provider spellings are retained in source_types.
LABELS = {
    "total_shots": ("shots", True),
    "shots": ("shots", True),
    "shots_on_target": ("shots_on_goal", True),
    "shots_on_goal": ("shots_on_goal", True),
    "shots_off_target": ("shots_off_goal", True),
    "blocked_shots": ("blocked_shots", True),
    "corners": ("corners", True),
    "corner_kicks": ("corners", True),
    "possession": ("possession", False),
    "ball_possession": ("possession", False),
    "expected_goals_xg": ("xg", False),
    "expected_goals": ("xg", False),
    "xg": ("xg", False),
    "offsides": ("offsides", True),
    "fouls": ("fouls", True),
    "yellow_cards": ("yellow_cards", True),
    "red_cards": ("red_cards", True),
    "goalkeeper_saves": ("goalkeeper_saves", True),
}


def _label(value):
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").casefold()).strip("_")


def _number(value, integer):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().replace(",", ".")
        if value.endswith("%"):
            value = value[:-1].strip()
        if not value or value.casefold() in {"-", "n/a", "null", "nan", "none"}:
            return None
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(num) or num < 0:
        return None
    if integer:
        if not num.is_integer():
            return None
        return int(num)
    return num


def _document(payload):
    if not isinstance(payload, dict):
        return None
    data = payload.get("data", payload)
    if not isinstance(data, dict) or data.get("stale") is True:
        return None
    if not str(data.get("match_id") or ""):
        return None
    header = data.get("header")
    if not isinstance(header, dict):
        return None
    home = header.get("home")
    away = header.get("away")
    if not isinstance(home, dict) or not isinstance(away, dict):
        return None
    hi, ai = str(home.get("id") or ""), str(away.get("id") or "")
    if not hi or not ai or hi == ai:
        return None
    date_str = data.get("match_date")
    if not isinstance(date_str, str):
        return None
    try:
        stamp = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
    except ValueError:
        return None
    if not (2000 <= stamp.year <= 2100):
        return None
    if not isinstance(data.get("stats"), list):
        return None
    return data


def normalize_statistics(payload):
    """Return paired stats or explicit conflicts, never silently take last duplicate.

    Presence of a value on only one side is insufficient for a canonical pair.
    LFA xG 0/0 is quarantined as a possible placeholder, not silently deleted.
    LFA kickoff dates without TZ remain provisional research facts, not SAFE IDs.
    """
    data = _document(payload)
    if data is None:
        return NormalizationOutput()

    seen = {}
    labels = {}
    conflicts = {}
    stats = {}
    source_types = {}

    for i, item in enumerate(data["stats"]):
        if not isinstance(item, dict):
            continue
        raw_label = str(item.get("label") or item.get("type") or "")
        spec = LABELS.get(_label(raw_label))
        if spec is None:
            continue
        key, integer = spec
        h = _number(item.get("home"), integer)
        a = _number(item.get("away"), integer)
        seen.setdefault(key, []).append((h, a))
        labels.setdefault(key, []).append(raw_label)

    for key, values in seen.items():
        label_list = sorted(set(labels[key]))
        source_types[key] = {
            "provider_labels": label_list,
            "external_match_id": str(data["match_id"]),
            "kickoff_timezone": "UTC_PROVISIONAL" if datetime.fromisoformat(
                data["match_date"].replace("Z", "+00:00")
            ).tzinfo is None else "EXPLICIT_OFFSET",
            "pair_required": True,
            "normalizer": VERSION,
        }
        if any(h is None or a is None for h, a in values):
            conflicts[key] = {"reason": "INCOMPLETE_OR_INVALID", "labels": label_list,
                              "raw_pairs": [list(pair) for pair in values]}
            continue
        if any(pair != values[0] for pair in values[1:]):
            conflicts[key] = {"reason": "DUPLICATE_DISAGREEMENT", "labels": label_list,
                              "raw_pairs": [list(pair) for pair in values]}
            continue
        h, a = values[0]
        if key == "xg" and h == a == 0:
            conflicts[key] = {"reason": "XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE",
                              "labels": label_list, "raw_pair": [h, a]}
            continue
        if key == "possession" and (h > 100 or a > 100 or abs(h + a - 100) > 1):
            conflicts[key] = {"reason": "POSSESSION_NOT_COMPLEMENTARY",
                              "labels": label_list, "raw_pair": [h, a]}
            continue
        stats[f"home_{key}"] = h
        stats[f"away_{key}"] = a

    # Guard against invalid cross-field relationships. Do not choose a winner.
    for side in ("home", "away"):
        shots = stats.get(f"{side}_shots")
        target = stats.get(f"{side}_shots_on_goal")
        if shots is not None and target is not None and target > shots:
            stats.pop("home_shots_on_goal", None)
            stats.pop("away_shots_on_goal", None)
            conflicts["shots_on_goal"] = {
                "reason": "SHOTS_ON_GOAL_EXCEED_TOTAL_SHOTS", "side": side}

    return NormalizationOutput(stats=stats, conflicts=conflicts, source_types=source_types)
