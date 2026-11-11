from __future__ import annotations

import os
from datetime import timedelta

from django.utils.translation import gettext
from django.utils import timezone

from web.services.media import team_logo_url, tournament_logo_url
from web.templatetags.entity_names import team_name_i18n
from web.services.tournaments import (
    FAVORITE_API_FOOTBALL,
    tournament_presentation,
)


OUTCOME_LABELS = {"H": "1", "D": "X", "A": "2"}
OUTCOME_LABEL_MSGIDS = {
    "H": "Победа хозяев",
    "D": "Ничья",
    "A": "Победа гостей",
}
PUBLIC_BASE_URL = os.getenv(
    "MAGICSCORE_PUBLIC_BASE_URL",
    "https://magicscore.pro",
).rstrip("/")


def _iso(value):
    return value.isoformat() if value is not None else None


def _external_id(obj):
    rows = getattr(obj, "_api_football_ids", ())
    if rows:
        return rows[0].external_id
    return (
        (getattr(obj, "raw_data", None) or {})
        .get("api_football", {})
        .get("id")
    )


def _outcome_label(outcome):
    msgid = OUTCOME_LABEL_MSGIDS.get(outcome)
    return gettext(msgid) if msgid else outcome


def _canonical_country(tournament, external_id):
    raw = tournament.raw_data or {}
    api_data = raw.get("api_football") or {}
    if api_data.get("country"):
        return api_data["country"]

    favorite = FAVORITE_API_FOOTBALL.get(str(external_id))
    if favorite:
        return favorite["country"]

    category = raw.get("category") or {}
    if not category:
        unique = raw.get("uniqueTournament") or {}
        category = unique.get("category") or {}
    category_country = category.get("country") or {}
    return (
        category_country.get("name")
        or category.get("name")
        or tournament.country_code
        or "World"
    )


def serialize_team(team):
    external_id = _external_id(team)
    return {
        "id": team.pk,
        "name": team.name,
        "display_name": team_name_i18n(team),
        "logo": team_logo_url(
            external_id,
            team_id=team.pk,
            raw_logo_url=(
                (team.raw_data or {})
                .get("api_football", {})
                .get("logo")
            ),
            country_code=team.country_code,
            is_national=(
                (team.raw_data or {})
                .get("api_football", {})
                .get("national") is True
            ),
        ),
    }


def serialize_favorite_team(favorite):
    return {
        "favorite_id": favorite.pk,
        "team": serialize_team(favorite.team),
    }


def serialize_league(tournament, *, priority=None):
    external_id = _external_id(tournament)
    presentation = tournament_presentation(
        tournament,
        api_football_id=external_id,
    )
    data = {
        "id": tournament.pk,
        "name": tournament.name,
        "display_name": presentation.tournament_name,
        "canonical_name": tournament.name,
        "country": _canonical_country(tournament, external_id),
        "country_name": presentation.region_name,
        "country_code": tournament.country_code or None,
        "logo": tournament_logo_url(external_id),
        "api_football_id": (
            int(external_id)
            if str(external_id or "").isdigit()
            else None
        ),
    }
    if priority is not None:
        data["priority"] = priority
    return data


def serialize_score(match):
    return {"home": match.home_score, "away": match.away_score}


def _stored_match_status(match):
    """Return the freshest verified persisted status; never infer a clock."""
    def status_from_payload(payload, *, expected_fixture=None):
        if not isinstance(payload, dict):
            return None
        api = payload.get("api_football") if "api_football" in payload else payload
        if not isinstance(api, dict):
            return None
        response = api.get("response")
        if isinstance(response, list):
            api = response[0] if len(response) == 1 and isinstance(response[0], dict) else {}
        fixture = api.get("fixture") if isinstance(api.get("fixture"), dict) else api
        fixture_id = fixture.get("id") if isinstance(fixture, dict) else None
        if expected_fixture is not None and str(fixture_id or "") != str(expected_fixture):
            return None
        value = fixture.get("status") if isinstance(fixture, dict) else None
        if not isinstance(value, dict):
            value = api.get("status")
        return value if isinstance(value, dict) else None

    expected_fixture = _external_id(match)
    raw = match.raw_data if isinstance(match.raw_data, dict) else {}
    status = status_from_payload(raw)
    observed_at = getattr(match, "updated_at", None)
    for row in (
        getattr(match, "_api_fixture_status_rows", ())
        if expected_fixture is not None else ()
    ):
        candidate = status_from_payload(row.data, expected_fixture=expected_fixture)
        if candidate is not None and (
            observed_at is None or row.fetched_at >= observed_at
        ):
            status, observed_at = candidate, row.fetched_at
    if not isinstance(status, dict):
        status = {}

    short = str(status.get("short") or "").strip().upper() or None
    canonical = str(match.status or "").strip().lower()
    canonical_short = {
        "finished": "FT", "postponed": "PST", "cancelled": "CANC",
        "interrupted": "INT", "suspended": "SUSP", "abandoned": "ABD",
        "awarded": "AWD", "walkover": "WO", "scheduled": "NS",
    }
    if canonical != "live":
        return canonical_short.get(canonical, short), None, None

    if observed_at is not None and observed_at < timezone.now() - timedelta(minutes=15):
        return "LIVE", None, None

    if short not in {"1H", "HT", "2H", "ET", "BT", "P", "LIVE"}:
        short = None
    elapsed = status.get("elapsed")
    minute = None
    if not isinstance(elapsed, bool):
        try:
            parsed = int(elapsed)
            minute = parsed if 0 <= parsed <= 150 else None
        except (TypeError, ValueError):
            pass
    extra = status.get("extra")
    status_extra = None
    if not isinstance(extra, bool):
        try:
            parsed_extra = int(extra)
            status_extra = parsed_extra if 0 <= parsed_extra <= 30 else None
        except (TypeError, ValueError):
            pass
    return short, minute, status_extra


def serialize_prediction(snapshot):
    if snapshot is None:
        return None

    result = None
    if snapshot.settled:
        result = {
            "outcome": snapshot.actual_outcome or None,
            "correct": snapshot.correct,
            "score": {
                "home": snapshot.home_score,
                "away": snapshot.away_score,
            },
        }

    return {
        "outcome": snapshot.predicted_outcome,
        "label": OUTCOME_LABELS.get(
            snapshot.predicted_outcome,
            snapshot.predicted_outcome,
        ),
        "prediction_label": _outcome_label(snapshot.predicted_outcome),
        "confidence": snapshot.confidence,
        "high_confidence": snapshot.high_confidence,
        "probabilities": {
            "home": snapshot.p_home,
            "draw": snapshot.p_draw,
            "away": snapshot.p_away,
        },
        "generated_at": _iso(snapshot.generated_at),
        "status": snapshot.settlement_status,
        "result": result,
    }


def serialize_match_summary(match):
    status_short, status_minute, status_extra = _stored_match_status(match)
    return {
        "id": match.pk,
        "fixture_id": _external_id(match),
        "kickoff": _iso(match.start_timestamp),
        "status": match.status,
        "status_short": status_short,
        "status_minute": status_minute,
        "status_extra": status_extra,
        "home": serialize_team(match.home_team),
        "away": serialize_team(match.away_team),
        "score": serialize_score(match),
        "prediction": serialize_prediction(
            getattr(match, "product_prediction", None)
        ),
    }


def serialize_match(match):
    data = serialize_match_summary(match)
    data.pop("prediction")
    data["league"] = serialize_league(match.tournament)
    return data


def serialize_legacy_match(match):
    """Preserve the pre-Phase-1 match-list contract for existing clients."""

    tournament = serialize_league(match.tournament)
    return {
        "id": match.pk,
        "kickoff": _iso(match.start_timestamp),
        "status": match.status,
        "home_team": {
            "id": match.home_team_id,
            "name": match.home_team.name,
            "display_name": team_name_i18n(match.home_team),
            "short_name": match.home_team.short_name,
            "country_code": match.home_team.country_code,
            "gender": match.home_team.gender,
        },
        "away_team": {
            "id": match.away_team_id,
            "name": match.away_team.name,
            "display_name": team_name_i18n(match.away_team),
            "short_name": match.away_team.short_name,
            "country_code": match.away_team.country_code,
            "gender": match.away_team.gender,
        },
        "tournament": {
            "id": match.tournament_id,
            "name": match.tournament.name,
            "country_code": match.tournament.country_code,
            "display_name": tournament["display_name"],
            "country_name": tournament["country_name"],
        },
        "season": {
            "id": match.season_id,
            "name": match.season.name,
        },
        "score": serialize_score(match),
        "prediction": serialize_prediction(match.product_prediction),
        "web_url": f"{PUBLIC_BASE_URL}/match/{match.pk}/",
    }


def serialize_official_pick(pick):
    if pick is None:
        return None

    snapshot = pick.prediction_snapshot
    metadata = pick.metadata if isinstance(pick.metadata, dict) else {}
    result = None
    if snapshot.settled:
        result = {
            "outcome": snapshot.actual_outcome or None,
            "correct": snapshot.correct,
            "score": {
                "home": snapshot.home_score,
                "away": snapshot.away_score,
            },
        }

    return {
        "id": pick.pk,
        "selection": pick.selected_outcome,
        "label": OUTCOME_LABELS.get(
            pick.selected_outcome,
            pick.selected_outcome,
        ),
        "selection_label": _outcome_label(pick.selected_outcome),
        "probability": pick.model_probability,
        "confidence": snapshot.confidence,
        "frozen_odds": pick.bookmaker_odds,
        "selected_at": _iso(pick.selected_at),
        "tier": metadata.get("signal_tier"),
        "status": snapshot.settlement_status,
        "result": result,
    }


def serialize_pick(pick):
    data = serialize_official_pick(pick)
    data["match"] = {
        key: value
        for key, value in serialize_match_summary(pick.match).items()
        if key != "prediction"
    }
    return data


def serialize_h2h(matches):
    return [
        {
            "id": match.pk,
            "kickoff": _iso(match.start_timestamp),
            "status": match.status,
            "home": {
                "id": match.home_team_id,
                "name": match.home_team.name,
                "display_name": team_name_i18n(match.home_team),
            },
            "away": {
                "id": match.away_team_id,
                "name": match.away_team.name,
                "display_name": team_name_i18n(match.away_team),
            },
            "score": serialize_score(match),
        }
        for match in matches
    ]


def serialize_sections(match_center):
    events = [
        {
            key: value
            for key, value in event.items()
            if not key.startswith("_")
        }
        for event in match_center["events"]
    ]

    lineups = None
    if (
        match_center["home_lineup"] is not None
        or match_center["away_lineup"] is not None
    ):
        lineups = {
            "home": match_center["home_lineup"],
            "away": match_center["away_lineup"],
        }

    result = {
        "statistics": match_center["statistics"],
        "lineups": lineups,
        "events": events,
        "h2h": serialize_h2h(match_center["h2h"]),
        "standings": (
            match_center["standings"]
            if match_center["standings"]["available"]
            else None
        ),
    }
    if match_center.get("period_scores"):
        result["period_scores"] = match_center["period_scores"]
    return result
