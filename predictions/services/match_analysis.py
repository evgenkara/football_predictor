"""Cutoff-safe structured pre-match analysis payload for Magicscore."""

from __future__ import annotations

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext, override

from football.models import (
    ExternalMatchId,
    ExternalTeamId,
    ExternalTournamentId,
    Match,
    TournamentStandings,
)
from predictions.services.product_records import (
    canonical_official_pick,
    product_official_pick_queryset,
    product_prediction_queryset,
)
from predictions.services.product_sync import (
    MODEL_VERSION,
    SNAPSHOT_LABEL,
)
from web.services.media import team_logo_url, tournament_logo_url
from web.services.tournaments import (
    FAVORITE_API_FOOTBALL,
    tournament_presentation,
)


API_FOOTBALL = "api_football"
SUPPORTED_LANGUAGES = {"ru", "en", "uk"}
FORM_LIMIT = 5
H2H_LIMIT = 5
STANDINGS_SCAN_LIMIT = 100

OUTCOME_MSGIDS = {
    "H": "Победа хозяев",
    "D": "Ничья",
    "A": "Победа гостей",
}


def _iso(value):
    return value.isoformat() if value is not None else None


def _language(value):
    code = (
        str(value or "ru")
        .strip()
        .replace("_", "-")
        .split("-", 1)[0]
        .lower()
    )
    if code not in SUPPORTED_LANGUAGES:
        raise ValueError(f"Unsupported language: {value!r}")
    return code


def _outcome_label(outcome):
    msgid = OUTCOME_MSGIDS.get(outcome)
    return gettext(msgid) if msgid else outcome


def _cached_external_id(obj):
    rows = getattr(obj, "_api_football_ids", None)
    if rows:
        return rows[0].external_id
    return None


def _match_external_id(match):
    cached = _cached_external_id(match)
    if cached is not None:
        return cached

    return (
        ExternalMatchId.objects
        .filter(
            match_id=match.pk,
            provider=API_FOOTBALL,
        )
        .values_list("external_id", flat=True)
        .first()
    )


def _team_external_id(team):
    cached = _cached_external_id(team)
    if cached is not None:
        return cached

    return (
        ExternalTeamId.objects
        .filter(
            team_id=team.pk,
            provider=API_FOOTBALL,
        )
        .values_list("external_id", flat=True)
        .first()
    )


def _tournament_external_id(tournament):
    cached = _cached_external_id(tournament)
    if cached is not None:
        return cached

    return (
        ExternalTournamentId.objects
        .filter(
            tournament_id=tournament.pk,
            provider=API_FOOTBALL,
        )
        .values_list("external_id", flat=True)
        .first()
    )


def _canonical_country(tournament, external_id):
    raw = (
        tournament.raw_data
        if isinstance(tournament.raw_data, dict)
        else {}
    )

    api_data = raw.get("api_football") or {}
    if api_data.get("country"):
        return api_data["country"]

    favorite = FAVORITE_API_FOOTBALL.get(str(external_id))
    if favorite:
        return favorite["country"]

    category = raw.get("category") or {}
    if not category:
        category = (
            (raw.get("uniqueTournament") or {})
            .get("category")
            or {}
        )

    category_country = category.get("country") or {}

    return (
        category_country.get("name")
        or category.get("name")
        or tournament.country_code
        or "World"
    )


def _serialize_team(team):
    external_id = _team_external_id(team)
    return {
        "id": team.pk,
        "name": team.name,
        "logo": team_logo_url(external_id),
    }


def _serialize_league(match):
    tournament = match.tournament
    external_id = _tournament_external_id(tournament)

    presentation = tournament_presentation(
        tournament,
        api_football_id=external_id,
    )

    return {
        "id": tournament.pk,
        "canonical_name": tournament.name,
        "display_name": presentation.tournament_name,
        "canonical_country": _canonical_country(
            tournament,
            external_id,
        ),
        "country_name": presentation.region_name,
        "country_code": tournament.country_code or None,
        "logo": tournament_logo_url(external_id),
        "season": {
            "id": match.season_id,
            "name": match.season.name,
        },
        # v1 intentionally refuses unverified raw fixture metadata.
        "round": None,
    }


def _safe_prediction(match, analysis_as_of):
    kickoff = match.start_timestamp

    return (
        product_prediction_queryset()
        .filter(
            match_id=match.pk,
            kickoff=kickoff,
            generated_at__lte=analysis_as_of,
            data_cutoff__lte=analysis_as_of,
            generated_at__lt=kickoff,
            data_cutoff__lt=kickoff,
        )
        .first()
    )


def _serialize_prediction(snapshot):
    if snapshot is None:
        return None

    return {
        "model_version": snapshot.model_version,
        "generated_at": _iso(snapshot.generated_at),
        "data_cutoff": _iso(snapshot.data_cutoff),
        "probabilities": {
            "home": snapshot.p_home,
            "draw": snapshot.p_draw,
            "away": snapshot.p_away,
        },
        "outcome": snapshot.predicted_outcome,
        "prediction_label": _outcome_label(
            snapshot.predicted_outcome
        ),
        "confidence": snapshot.confidence,
        "high_confidence": snapshot.high_confidence,
    }


def _safe_official_pick(match, analysis_as_of):
    kickoff = match.start_timestamp

    picks = list(
        product_official_pick_queryset()
        .filter(
            match_id=match.pk,
            selected_at__lte=analysis_as_of,
            selected_at__lt=kickoff,

            prediction_snapshot__match_id=match.pk,
            prediction_snapshot__model_version=MODEL_VERSION,
            prediction_snapshot__snapshot_label__iexact=SNAPSHOT_LABEL,
            prediction_snapshot__kickoff=kickoff,
            prediction_snapshot__generated_at__lte=analysis_as_of,
            prediction_snapshot__generated_at__lt=kickoff,
            prediction_snapshot__data_cutoff__lte=analysis_as_of,
            prediction_snapshot__data_cutoff__lt=kickoff,

            odds_snapshot__match_id=match.pk,
            odds_snapshot__kickoff=kickoff,
            odds_snapshot__available=True,
            odds_snapshot__captured_at__lte=analysis_as_of,
            odds_snapshot__captured_at__lt=kickoff,
        )
    )

    return canonical_official_pick(picks)


def _serialize_official_pick(pick):
    if pick is None:
        return None

    metadata = (
        pick.metadata
        if isinstance(pick.metadata, dict)
        else {}
    )

    return {
        "id": pick.pk,
        "selection": pick.selected_outcome,
        "selection_label": _outcome_label(
            pick.selected_outcome
        ),
        "probability": pick.model_probability,
        "frozen_odds": pick.bookmaker_odds,
        "market_fair_probability": (
            pick.market_fair_probability
        ),
        "edge": pick.edge,
        "bookmaker_count": pick.bookmaker_count,
        "odds_captured_at": _iso(
            pick.odds_snapshot.captured_at
        ),
        "selected_at": _iso(pick.selected_at),
        "tier": metadata.get("signal_tier"),
    }


def _split(row):
    if not isinstance(row, dict):
        return None

    goals = row.get("goals") or {}

    return {
        "played": row.get("played"),
        "win": row.get("win"),
        "draw": row.get("draw"),
        "lose": row.get("lose"),
        "goals_for": goals.get("for"),
        "goals_against": goals.get("against"),
    }


def _serialize_standing(row):
    if not isinstance(row, dict):
        return None

    all_stats = row.get("all") or {}
    goals = all_stats.get("goals") or {}

    form = row.get("form") or ""
    if isinstance(form, str):
        form = list(form[-5:])
    elif isinstance(form, list):
        form = form[-5:]
    else:
        form = []

    team = row.get("team") or {}

    return {
        "rank": row.get("rank"),
        "team_id": team.get("id"),
        "team_name": team.get("name"),
        "played": all_stats.get("played"),
        "win": all_stats.get("win"),
        "draw": all_stats.get("draw"),
        "lose": all_stats.get("lose"),
        "goals_for": goals.get("for"),
        "goals_against": goals.get("against"),
        "goal_diff": row.get("goalsDiff"),
        "points": row.get("points"),
        "form": form,
        "home_split": _split(row.get("home")),
        "away_split": _split(row.get("away")),
        "group": row.get("group") or "",
    }


def _standings_groups(data):
    if not isinstance(data, dict):
        return []

    response = data.get("response")
    if not isinstance(response, list) or not response:
        return []

    result = []

    for item in response:
        if not isinstance(item, dict):
            continue

        league = item.get("league") or {}
        groups = league.get("standings") or []

        if not isinstance(groups, list):
            continue

        for group in groups:
            if isinstance(group, list) and group:
                result.append(group)

    return result


def _select_standings(match, analysis_as_of):
    home_external = _team_external_id(match.home_team)
    away_external = _team_external_id(match.away_team)

    if home_external is None or away_external is None:
        return None, None, "standings_team_mapping_missing"

    target_ids = {
        str(home_external),
        str(away_external),
    }

    snapshots = (
        TournamentStandings.objects
        .filter(
            tournament_id=match.tournament_id,
            season_id=match.season_id,
            provider=API_FOOTBALL,
            fetched_at__lte=analysis_as_of,
        )
        .order_by("-fetched_at", "-pk")[
            :STANDINGS_SCAN_LIMIT
        ]
    )

    for stored in snapshots:
        for group in _standings_groups(stored.data):
            by_id = {}

            for raw_row in group:
                if not isinstance(raw_row, dict):
                    continue

                team = raw_row.get("team") or {}
                team_id = team.get("id")

                if team_id is not None:
                    by_id[str(team_id)] = raw_row

            if not target_ids.issubset(by_id):
                continue

            return (
                {
                    "updated_at": _iso(stored.fetched_at),
                    "home": _serialize_standing(
                        by_id[str(home_external)]
                    ),
                    "away": _serialize_standing(
                        by_id[str(away_external)]
                    ),
                },
                stored.fetched_at,
                None,
            )

    later_exists = (
        TournamentStandings.objects
        .filter(
            tournament_id=match.tournament_id,
            season_id=match.season_id,
            provider=API_FOOTBALL,
            fetched_at__gt=analysis_as_of,
        )
        .exists()
    )

    warning = (
        "standings_after_cutoff"
        if later_exists
        else "standings_missing"
    )

    return None, None, warning


def _result_for_team(match, team_id):
    if (
        match.home_score is None
        or match.away_score is None
    ):
        return None

    if match.home_team_id == team_id:
        goals_for = match.home_score
        goals_against = match.away_score
    else:
        goals_for = match.away_score
        goals_against = match.home_score

    if goals_for > goals_against:
        return "W"
    if goals_for < goals_against:
        return "L"
    return "D"


def _recent_queryset(team_id, target, analysis_as_of):
    return (
        Match.objects
        .filter(
            Q(home_team_id=team_id)
            | Q(away_team_id=team_id),
            status="finished",
            start_timestamp__lt=target.start_timestamp,
            start_timestamp__lte=analysis_as_of,
            updated_at__lte=analysis_as_of,
            home_score__isnull=False,
            away_score__isnull=False,
        )
        .exclude(pk=target.pk)
        .select_related("home_team", "away_team")
        .order_by("-start_timestamp", "-pk")
    )


def _form_row(match, team_id):
    is_home = match.home_team_id == team_id

    opponent = (
        match.away_team
        if is_home
        else match.home_team
    )

    goals_for = (
        match.home_score
        if is_home
        else match.away_score
    )
    goals_against = (
        match.away_score
        if is_home
        else match.home_score
    )

    return {
        "id": match.pk,
        "kickoff": _iso(match.start_timestamp),
        "opponent": {
            "id": opponent.pk,
            "name": opponent.name,
        },
        "venue": "H" if is_home else "A",
        "score": {
            "for": goals_for,
            "against": goals_against,
        },
        "result": _result_for_team(match, team_id),
    }


def _venue_sequence(
    team_id,
    target,
    analysis_as_of,
    *,
    venue,
):
    filters = {
        "status": "finished",
        "start_timestamp__lt": target.start_timestamp,
        "start_timestamp__lte": analysis_as_of,
        "updated_at__lte": analysis_as_of,
        "home_score__isnull": False,
        "away_score__isnull": False,
    }

    if venue == "H":
        filters["home_team_id"] = team_id
    else:
        filters["away_team_id"] = team_id

    rows = (
        Match.objects
        .filter(**filters)
        .exclude(pk=target.pk)
        .order_by("-start_timestamp", "-pk")[:FORM_LIMIT]
    )

    return [
        _result_for_team(row, team_id)
        for row in rows
    ]


def _build_form(
    team_id,
    target,
    analysis_as_of,
    *,
    venue,
):
    matches = list(
        _recent_queryset(
            team_id,
            target,
            analysis_as_of,
        )[:FORM_LIMIT]
    )

    rows = [
        _form_row(match, team_id)
        for match in matches
    ]

    sequence = [
        row["result"]
        for row in rows
        if row["result"] is not None
    ]

    result = {
        "sample_size": len(rows),
        "last_five": rows,
        "sequence": sequence,
        "wins": sequence.count("W"),
        "draws": sequence.count("D"),
        "losses": sequence.count("L"),
        "goals_for": sum(
            row["score"]["for"]
            for row in rows
        ),
        "goals_against": sum(
            row["score"]["against"]
            for row in rows
        ),
    }

    if venue == "H":
        result["home_sequence"] = _venue_sequence(
            team_id,
            target,
            analysis_as_of,
            venue="H",
        )
    else:
        result["away_sequence"] = _venue_sequence(
            team_id,
            target,
            analysis_as_of,
            venue="A",
        )

    return result


def _build_h2h(target, analysis_as_of):
    matches = list(
        Match.objects
        .filter(
            (
                Q(
                    home_team_id=target.home_team_id,
                    away_team_id=target.away_team_id,
                )
                |
                Q(
                    home_team_id=target.away_team_id,
                    away_team_id=target.home_team_id,
                )
            ),
            status="finished",
            start_timestamp__lt=target.start_timestamp,
            start_timestamp__lte=analysis_as_of,
            updated_at__lte=analysis_as_of,
            home_score__isnull=False,
            away_score__isnull=False,
        )
        .exclude(pk=target.pk)
        .select_related("home_team", "away_team")
        .order_by("-start_timestamp", "-pk")[:H2H_LIMIT]
    )

    rows = []
    target_home_wins = 0
    draws = 0
    target_away_wins = 0
    target_home_goals = 0
    target_away_goals = 0

    for match in matches:
        rows.append({
            "id": match.pk,
            "kickoff": _iso(match.start_timestamp),
            "home": {
                "id": match.home_team_id,
                "name": match.home_team.name,
            },
            "away": {
                "id": match.away_team_id,
                "name": match.away_team.name,
            },
            "score": {
                "home": match.home_score,
                "away": match.away_score,
            },
        })

        if match.home_team_id == target.home_team_id:
            home_goals = match.home_score
            away_goals = match.away_score
        else:
            home_goals = match.away_score
            away_goals = match.home_score

        target_home_goals += home_goals
        target_away_goals += away_goals

        if home_goals > away_goals:
            target_home_wins += 1
        elif home_goals < away_goals:
            target_away_wins += 1
        else:
            draws += 1

    return {
        "matches": rows,
        "sample_size": len(rows),
        "home_team_wins": target_home_wins,
        "draws": draws,
        "away_team_wins": target_away_wins,
        "home_team_goals": target_home_goals,
        "away_team_goals": target_away_goals,
    }


def build_match_analysis_payload(
    match,
    *,
    analysis_as_of,
    language="ru",
):
    """Build deterministic pre-match data using a hard information cutoff."""

    language = _language(language)

    if analysis_as_of is None:
        raise ValueError("analysis_as_of is required")

    if timezone.is_naive(analysis_as_of):
        raise ValueError(
            "analysis_as_of must be timezone-aware"
        )

    kickoff = match.start_timestamp

    if analysis_as_of >= kickoff:
        raise ValueError(
            "analysis_as_of must be before kickoff"
        )

    prediction = _safe_prediction(
        match,
        analysis_as_of,
    )
    official_pick = _safe_official_pick(
        match,
        analysis_as_of,
    )

    standings, standings_dt, standings_warning = (
        _select_standings(
            match,
            analysis_as_of,
        )
    )

    home_form = _build_form(
        match.home_team_id,
        match,
        analysis_as_of,
        venue="H",
    )
    away_form = _build_form(
        match.away_team_id,
        match,
        analysis_as_of,
        venue="A",
    )

    h2h = _build_h2h(
        match,
        analysis_as_of,
    )

    warnings = []

    if prediction is None:
        warnings.append("prediction_missing")

    if official_pick is None:
        warnings.append("official_pick_missing")

    if standings_warning:
        warnings.append(standings_warning)

    if home_form["sample_size"] < FORM_LIMIT:
        warnings.append("insufficient_home_form")

    if away_form["sample_size"] < FORM_LIMIT:
        warnings.append("insufficient_away_form")

    if h2h["sample_size"] == 0:
        warnings.append("no_h2h")

    if official_pick is not None:
        warnings.append("selected_market_only")

    standings_age_seconds = None

    if standings_dt is not None:
        standings_age_seconds = max(
            0,
            int(
                (
                    analysis_as_of
                    - standings_dt
                ).total_seconds()
            ),
        )

    with override(language):
        match_payload = {
            "id": match.pk,
            "fixture_id": _match_external_id(match),
            "kickoff": _iso(kickoff),
            # Current canonical status is mutable and cannot be
            # reconstructed reliably at an historical pre-match cutoff.
            "status": None,
            "home": _serialize_team(match.home_team),
            "away": _serialize_team(match.away_team),

            # Deliberately unavailable in v1 until
            # raw fixture identity/kickoff validation exists.
            "venue": None,
            "referee": None,
        }

        league_payload = _serialize_league(match)

        prediction_payload = _serialize_prediction(
            prediction
        )

        official_pick_payload = (
            _serialize_official_pick(
                official_pick
            )
        )

    market_scope = (
        "official_pick_selected_outcome"
        if official_pick is not None
        else "none"
    )

    return {
        "schema_version": 1,
        "analysis_as_of": _iso(analysis_as_of),

        "match": match_payload,
        "league": league_payload,

        "prediction": prediction_payload,
        "official_pick": official_pick_payload,

        "market": {
            "scope": market_scope,
            "full_1x2_available": False,
        },

        "standings": standings,

        "form": {
            "home": home_form,
            "away": away_form,
        },

        "h2h": h2h,

        "signals": {
            "production_prediction": (
                prediction is not None
            ),
            "official_pick": (
                official_pick is not None
            ),
        },

        "data_quality": {
            "cutoff": _iso(analysis_as_of),
            "all_sources_pre_kickoff": True,

            "prediction_available": (
                prediction is not None
            ),
            "official_pick_available": (
                official_pick is not None
            ),

            "standings_available": (
                standings is not None
            ),
            "standings_updated_at": (
                _iso(standings_dt)
            ),
            "standings_age_seconds": (
                standings_age_seconds
            ),

            "form_sample": {
                "home": home_form["sample_size"],
                "away": away_form["sample_size"],
            },

            "h2h_sample": h2h["sample_size"],
            "market_scope": market_scope,

            "warnings": warnings,
        },
    }
