"""Strict BSD-to-canonical match identity confirmation; never fuzzy-promote."""
from __future__ import annotations

import unicodedata


def _exact(value):
    if not isinstance(value, str) or not value.strip():
        return ""
    text = unicodedata.normalize("NFKD", value).casefold()
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return "".join(char for char in text if char.isalnum())


def strict_bsd_identity(link):
    """Independent exact home/away names plus near-exact kickoff and IDs.

    Never infer equivalent club aliases; those remain safely unresolved.
    """
    match = getattr(link, "match", None)
    if (match is None or not getattr(match, "home_team_id", None)
            or not getattr(match, "away_team_id", None)
            or not link.source_kickoff or not match.start_timestamp
            or not link.external_match_id or not link.external_home_team_id
            or not link.external_away_team_id
            or not link.is_safe
            or abs((link.source_kickoff - match.start_timestamp).total_seconds()) > 120):
        return False
    if (not _exact(link.external_home_name)
            or not _exact(link.external_away_name)):
        return False
    return (
        _exact(link.external_home_name) == _exact(match.home_team.name)
        and _exact(link.external_away_name) == _exact(match.away_team.name)
        and link.external_home_team_id != link.external_away_team_id
    )


def ensure_bsd_verified(link):
    """Mark only deterministic exact IDs, keeping evidence for later review."""
    if link.is_verified:
        return True
    if not strict_bsd_identity(link):
        return False
    evidence = link.evidence if isinstance(link.evidence, dict) else {}
    link.evidence = {
        **evidence, "verified_rule": "bsd_exact_names_teams_kickoff_v1",
    }
    link.is_verified = True
    link.save(update_fields=("is_verified", "evidence", "updated_at"))
    return True
