import re

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from football.models import (
    ExternalTeamId,
    Match,
    Team,
)

from web.services.media import team_logo_url
from web.services.tournaments import tournament_presentation


def _tournament_display(tournament):
    if tournament is None:
        return ""

    return tournament_presentation(
        tournament
    ).title


def team_slug(team):
    stored_slug = (team.slug or "").strip()

    # Keep the persisted public slug authoritative whenever it can
    # be represented by Django's <slug:slug> route converter.
    if re.fullmatch(r"[-a-zA-Z0-9_]+", stored_slug):
        return stored_slug

    return slugify(team.name) or f"team-{team.pk}"


def team_url(team):
    return reverse(
        "web:team-detail",
        kwargs={
            "team_id": team.pk,
            "slug": team_slug(team),
        },
    )


def team_logo(team):
    external_id = (
        ExternalTeamId.objects
        .filter(
            team_id=team.pk,
            provider="api_football",
        )
        .values_list(
            "external_id",
            flat=True,
        )
        .first()
    )

    if not external_id:
        return None

    return team_logo_url(
        external_id,
        team_id=team.pk,
        raw_logo_url=(
            (team.raw_data or {})
            .get("api_football", {})
            .get("logo")
        ),
    )


def _logo_map(team_ids):
    return {
        row.team_id: (
            team_logo_url(
                row.external_id,
                team_id=row.team_id,
                raw_logo_url=(
                    (row.team.raw_data or {})
                    .get("api_football", {})
                    .get("logo")
                ),
            )
            if row.external_id
            else None
        )
        for row in (
            ExternalTeamId.objects
            .filter(
                team_id__in=team_ids,
                provider="api_football",
            )
            .select_related("team")
        )
    }


def _match_row(match, team, logos):
    is_home = match.home_team_id == team.pk

    opponent = (
        match.away_team
        if is_home
        else match.home_team
    )

    result = None

    if (
        match.home_score is not None
        and match.away_score is not None
    ):
        team_score = (
            match.home_score
            if is_home
            else match.away_score
        )

        opponent_score = (
            match.away_score
            if is_home
            else match.home_score
        )

        if team_score > opponent_score:
            result = "W"
        elif team_score < opponent_score:
            result = "L"
        else:
            result = "D"

    tournament_name = _tournament_display(
        match.tournament
    )

    return {
        "match": match,
        "match_url": reverse(
            "web:match-detail",
            kwargs={
                "match_id": match.pk,
            },
        ),

        # Keep opponent fields for backwards compatibility.
        "opponent": opponent,
        "opponent_url": team_url(opponent),
        "opponent_logo": logos.get(
            opponent.pk
        ),

        # Full fixture representation for Team Center.
        "home_team": match.home_team,
        "away_team": match.away_team,

        "home_logo": logos.get(
            match.home_team_id
        ),
        "away_logo": logos.get(
            match.away_team_id
        ),

        "home_is_current": (
            match.home_team_id == team.pk
        ),
        "away_is_current": (
            match.away_team_id == team.pk
        ),

        "home_score": match.home_score,
        "away_score": match.away_score,

        "tournament_name": tournament_name,
        "venue": "H" if is_home else "A",
        "result": result,

        "score": (
            f"{match.home_score}:"
            f"{match.away_score}"
            if (
                match.home_score is not None
                and match.away_score is not None
            )
            else None
        ),
    }


def build_team_center(team):
    now = timezone.now()

    base = (
        Match.objects
        .filter(
            Q(home_team=team)
            | Q(away_team=team)
        )
        .select_related(
            "home_team",
            "away_team",
            "tournament",
            "season",
        )
    )

    recent = list(
        base
        .filter(
            start_timestamp__lte=now,
            home_score__isnull=False,
            away_score__isnull=False,
        )
        .order_by(
            "-start_timestamp"
        )[:15]
    )

    upcoming = list(
        base
        .filter(
            start_timestamp__gt=now,
        )
        .order_by(
            "start_timestamp"
        )[:15]
    )

    related_team_ids = {
        team.pk,
    }

    for match in (
        recent
        + upcoming
    ):
        related_team_ids.add(
            match.home_team_id
        )
        related_team_ids.add(
            match.away_team_id
        )

    logos = _logo_map(
        related_team_ids
    )

    reference_match = (
        upcoming[0]
        if upcoming
        else (
            recent[0]
            if recent
            else None
        )
    )

    current_tournament = None

    if reference_match:
        current_tournament = _tournament_display(
            reference_match.tournament
        )

    return {
        "team": team,
        "team_logo": logos.get(
            team.pk
        ),
        "team_url": team_url(team),
        "current_tournament": (
            current_tournament
        ),
        "recent_matches": [
            _match_row(
                match,
                team,
                logos,
            )
            for match in recent
        ],
        "upcoming_matches": [
            _match_row(
                match,
                team,
                logos,
            )
            for match in upcoming
        ],
    }
