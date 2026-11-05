"""Shadow-only quality evidence for already-renderable native player pages.

This module never reads providers, writes a database, or changes a sitemap.
The classification is descriptive; it is NOT a Google quality judgment or
permission to remove a URL. Evidence comes from player_profile(), which has
already merged stored API-Football, season, club and offline Wikimedia facts.
"""
from __future__ import annotations

from collections import Counter


GRADES = ("full", "partial", "minimal")


def _present(value):
    return bool(value.strip()) if isinstance(value, str) else bool(value)


def classify_rendered_profile(context):
    """Classify the actual page context, never just the newest raw card.

    A name is mandatory. A single reliable bio field counts as biography;
    season/club/history evidence counts as career. Transfers count as career
    activity, never as invented season statistics. An image alone is not depth.
    """
    if not isinstance(context, dict) or not isinstance(context.get("player"), dict):
        return {"grade": "unrenderable", "signals": [], "missing": ["profile"]}
    player = context["player"]
    if not _present(player.get("name")):
        return {"grade": "unrenderable", "signals": [], "missing": ["name"]}

    signals = []
    for field in ("birth_date", "nationality", "birth_place", "height", "weight"):
        if _present(player.get(field)):
            signals.append("bio:" + field)

    # These are already independently verified/merged by player_profile.
    for field in ("statistics", "career_by_season", "career_clubs", "transfers"):
        if context.get(field):
            signals.append("career:" + field)
    if context.get("has_membership_history"):
        signals.append("career:membership_history")

    wikimedia = context.get("wikimedia") or {}
    if isinstance(wikimedia, dict) and wikimedia.get("career"):
        signals.append("career:offline_wikimedia")

    has_bio = any(item.startswith("bio:") for item in signals)
    has_career = any(item.startswith("career:") for item in signals)
    # An isolated transfer event is useful, but not a season-by-season
    # career. A FULL grade requires genuine season or membership evidence.
    has_detailed_career = any(item in signals for item in (
        "career:statistics", "career:career_by_season",
        "career:membership_history", "career:offline_wikimedia",
    ))
    grade = "full" if has_bio and has_detailed_career else (
        "partial" if has_bio or has_career else "minimal"
    )
    return {
        "grade": grade,
        "signals": sorted(set(signals)),
        "missing": [name for name, ok in (("biography", has_bio), ("career", has_career)) if not ok],
    }


def release_gate(public_ids, classified_rows, *, max_drop_ratio=0.05):
    """Hypothetical proposal gate; this function never publishes anything.

    Reject partial coverage, invalid IDs, additions, and loss greater than 5%.
    A passing result still requires a separate, reviewed rollout and backup.
    """
    ids = tuple(public_ids)
    if not ids or len(ids) != len(set(ids)):
        return {"approved": False, "reason": "invalid_public_baseline"}
    rows = list(classified_rows)
    by_id = {row.get("id"): row.get("grade") for row in rows if isinstance(row, dict)}
    if len(by_id) != len(ids) or set(by_id) != set(ids):
        return {"approved": False, "reason": "incomplete_or_duplicate_coverage"}
    if len(rows) != len(ids) or any(grade not in GRADES for grade in by_id.values()):
        return {"approved": False, "reason": "invalid_classification"}
    retained = sum(grade != "minimal" for grade in by_id.values())
    if retained / len(ids) < (1.0 - max_drop_ratio):
        return {"approved": False, "reason": "excessive_candidate_shrink",
                "original": len(ids), "candidate": retained}
    return {"approved": True, "reason": "shadow_gate_only_no_publication",
            "original": len(ids), "candidate": retained}


def summarize(rows):
    count = Counter(row.get("grade") for row in rows)
    return {grade: count[grade] for grade in (*GRADES, "unrenderable")}
